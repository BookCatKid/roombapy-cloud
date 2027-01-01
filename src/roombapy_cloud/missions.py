"""Classic mission timelines and cleaning history."""

from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import IntEnum, IntFlag, StrEnum
from itertools import accumulate, chain
from math import sqrt
from typing import (
    TYPE_CHECKING,
    Literal,
    NamedTuple,
    NotRequired,
    Required,
    TypedDict,
)

from .commands import (
    AreaDetails,
    AreaTarget,
    AreaType,
    CommandPayload,
    MissionCommand,
    MissionInitiator,
    area_details,
    command_needs_area_names,
    read_command,
    read_mission_initiator,
)
from .docks import DockHistory, DockState, EvacuationReport, read_dock_state
from .estimates import TimeEstimate, area_estimate_minutes
from .faults import MissionFault, reported_fault
from .maintenance import estimated_distance_feet
from .maps import (
    AreaPolicy,
    MapVersion,
    SmartMap,
    read_polygon_outlines,
)
from .modes import ObstacleSensitivity, read_obstacle_sensitivities
from .pads import (
    PadCategory,
    PassOverlap,
)
from .sku import SkuType, classify_sku
from .teaming import TeamingReport, teaming_reports_by_mission

if TYPE_CHECKING:
    from .geometry import MapGeometry


class MissionFlag(IntFlag):
    """Flags set by the reporting firmware. Unknown bits are preserved.

    The four low bits use Classic app labels. Legacy firmware can set
    BIN_FULL for double passes and BIN_REMOVED for disabled edge cleaning.
    Use bin_full_time for recorded intervals and CurrentState.bin_present
    for the live sensor reading.

    A non-automatic cleaning mode need not be performance mode. Careful
    drive can apply to just one region. Unsupported flags can be absent.
    """

    BIN_FULL = 1
    BIN_REMOVED = 2
    DOCK_KNOWN = 4
    AUDIO_ACTIVE = 8
    NON_AUTO_CLEANING_MODE = 16
    PAUSE_ON_FULL_BIN = 32
    PERFORMANCE_MODE = 64
    AUTOMATIC_PASSES_DISABLED = 1024
    CAREFUL_DRIVE = 4096


class MissionOutcome(StrEnum):
    """Gateway result or Classic history classification.

    INCOMPLETE_CAN_RETURN describes the historical run. Check current
    action availability before requesting a new cleaning.
    """

    COMPLETED = "ok"
    CANCELLED = "cncl"
    STUCK = "stuck"
    CLOCK_ERROR = "schErr"
    LOW_BATTERY = "bat"
    BUSY = "busy"
    FULL = "full"
    EMPTY = "empty"
    INCOMPLETE = "inc"
    INCOMPLETE_CAN_RETURN = "incomplete_can_return"
    UNKNOWN = "unknown"
    DND_END = "dndEnd"
    RETURN_HOME_END = "returnHomeEnd"
    NONE = "none"

    @classmethod
    def from_report(cls, code: str) -> "MissionOutcome":
        if code in cls and code != cls.INCOMPLETE_CAN_RETURN:
            return cls(code)
        return cls.UNKNOWN


class VisitCode(IntEnum):
    """Detailed area codes from the Sapphire timeline writer.

    REMOVED_FROM_AREA is grouped under UPCOMING by Classic. An intermediate
    pass can still have more work pending. Codes 2 and 3 remain numeric.
    """

    FINISHED = 0
    INTERMEDIATE_PASS = 1
    REMOVED_FROM_AREA = 4
    USER_CANCELLED = 5
    ROBOT_ABORTED = 6
    USER_SKIPPED = 7
    BLOCKED_OR_DEPRIORITIZED = 8


class VisitStatus(StrEnum):
    """Classic timeline classification for an individual room or zone.

    UPCOMING can remain in a finished report and does not predict a later visit.
    """

    COMPLETE = "complete"
    ERROR = "error"
    UPCOMING = "upcoming"
    SKIPPED = "skipped"


class IntervalKind(StrEnum):
    ERROR = "error"
    PAUSE = "pause"
    TRAVEL = "travel"
    CHARGING = "charge"
    EVACUATION = "evac"
    BIN_FULL = "binFull"
    TANK_EMPTY = "tankEmpty"
    REFILL = "refill"
    PAD_WASH = "padWash"
    PAD_DRY = "padDry"
    PAD_WETTING = "wetOut"
    RELOCALIZATION = "reloc"
    TENTATIVE_LOCATION = "tentativeLoc"
    DISCOVERY = "disc"
    EXPLORATION = "explore"
    KIDNAPPED = "kidnap"
    OVERALL_CLEANING = "oClean"


class TimelineErrorType(IntEnum):
    """Robot classification of a timeline error, when supplied."""

    RECOVERABLE = 1
    FATAL = 2
    CARPET_DETECTION = 3
    START_REFUSAL = 4


class TravelStatus(IntEnum):
    """Result of a trip. Arrival does not establish a cleaning visit.

    A stopped trip can accompany a user-ended mission. A plan change or
    another destination can interrupt a trip. Neither identifies why the
    mission itself ended.
    """

    ARRIVED = 0
    FAILED = 1
    STOPPED = 2
    SKIPPED = 3
    INTERRUPTED = 4


class TravelDestination(StrEnum):
    DOCK = "dock"
    ROOM = "room"
    ZONE = "zone"
    POLYGON = "poly"
    WAYPOINT = "waypoint"
    UNSPECIFIED = "unspecified"


_AREA_TYPES = {"room": AreaType.ROOM, "zone": AreaType.ZONE}


class TimelineMarker(StrEnum):
    """Area targets and mission markers in current and planned events."""

    ROOM = "room"
    ZONE = "zone"
    POLYGON = "poly"
    WAYPOINT = "waypoint"
    TRAVERSAL = "traversal"
    PLAN = "plan"
    START = "start"
    FINISH = "fin"
    COMMAND = "cmd"
    UNKNOWN = "unknown"


class DockReturnReason(IntEnum):
    """Why a Classic timeline reports travel to the dock."""

    RECHARGE = 0
    END_MISSION = 1
    EMPTY_BIN = 2
    RELOCALIZE = 3
    ERROR_ENDING_MISSION = 4
    TANK_LOW = 5
    USER_ENDED_MISSION = 6
    ERROR_MAY_RESUME = 7
    PLAN_PATH = 8
    UNKNOWN = 9
    REFILL_TANK = 10
    WASH_PAD = 11

    @property
    def ends_mission(self) -> bool:
        """Whether Classic classifies this reason as a final return."""
        return self in (
            DockReturnReason.END_MISSION,
            DockReturnReason.ERROR_ENDING_MISSION,
            DockReturnReason.USER_ENDED_MISSION,
        )


@dataclass(frozen=True, slots=True)
class TravelDetails:
    """Reported destination and travel codes, independent of any later visit."""

    destination: TravelDestination | str
    status_code: TravelStatus | int | None
    reason_code: int | None
    version: MapVersion | None = None
    area_id: str | None = None
    name: str | None = None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)

    @property
    def area_type(self) -> AreaType | None:
        """Room or zone kind for a mapped travel destination."""
        return _AREA_TYPES.get(self.destination)

    @property
    def dock_reason(self) -> DockReturnReason | None:
        """Return the dock reason when supplied, retaining unknown values in reason_code."""
        if (
            self.destination is not TravelDestination.DOCK
            or self.reason_code is None
        ):
            return None
        if self.reason_code in DockReturnReason:
            return DockReturnReason(self.reason_code)
        return DockReturnReason.UNKNOWN

    @property
    def skipped(self) -> bool | None:
        """Whether Classic marks this trip to an area as skipped."""
        if self.status_code is None:
            return None
        if self.destination not in (
            TravelDestination.ROOM,
            TravelDestination.ZONE,
            TravelDestination.POLYGON,
        ):
            return None
        return self.status_code == TravelStatus.SKIPPED


@dataclass(frozen=True, slots=True)
class LocalizationDetails:
    """Map reported at the start and map confirmed at the end, if available."""

    initial_map_id: str | None
    initial_version_id: str | None
    confirmed_map_id: str | None
    confirmed_version_id: str | None

    @property
    def initial_version(self) -> MapVersion | None:
        if self.initial_map_id is None or self.initial_version_id is None:
            return None
        return MapVersion(self.initial_map_id, self.initial_version_id)

    @property
    def confirmed_version(self) -> MapVersion | None:
        if self.confirmed_map_id is None or self.confirmed_version_id is None:
            return None
        return MapVersion(self.confirmed_map_id, self.confirmed_version_id)


@dataclass(frozen=True, slots=True)
class MopService:
    """Service details. The firmware unit for fluid amount is unconfirmed."""

    dock_state: DockState | int | None = None
    error_code: int | None = None
    raw_fluid_amount: int | None = None
    wash_reason: int | None = None
    wetting_type: int | None = None
    wetting_status: int | None = None


@dataclass(frozen=True, slots=True)
class DiscoveredRoom:
    """Room identified when discovery ended, independent of cleaning visits."""

    version: MapVersion
    room_id: str
    name: str | None = None
    area_policy: AreaPolicy | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _TimedEvent:
    started_at: datetime
    ended_at: datetime

    @property
    def elapsed(self) -> timedelta:
        """Time between the reported timestamps, including interruptions."""
        return self.ended_at - self.started_at


@dataclass(frozen=True, slots=True)
class MissionInterval(_TimedEvent):
    """A finished timeline interval. Its error code is local to that event."""

    kind: IntervalKind
    travel: TravelDetails | None = None
    error_code: int | None = None
    error_type: TimelineErrorType | int | None = None
    fault: MissionFault | None = None
    service: MopService | None = None
    localization: LocalizationDetails | None = None
    discovered_room: DiscoveredRoom | None = None


@dataclass(frozen=True, slots=True)
class CommandEvent:
    """An action recorded during a mission. Its command may carry a separate timestamp."""

    recorded_at: datetime
    command: MissionCommand


@dataclass(frozen=True, slots=True)
class PlannedArea:
    kind: AreaType
    area_id: str
    name: str | None = None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class PlannedPolygon:
    polygon_id: str | None


class PlanKind(StrEnum):
    WHOLE_HOME = "all"
    DIRECTED = "drc"
    TRAINING = "train"


@dataclass(frozen=True, slots=True)
class PlanEvent:
    """A reported plan before subtracting visits. Finished plans retain source order.

    Only ordered plans prescribe the target sequence.
    A plan without a revision cannot be matched to named map areas.
    """

    recorded_at: datetime | None
    kind: PlanKind | str
    map_id: str
    map_version_id: str | None
    ordered: bool
    targets: tuple[PlannedArea | PlannedPolygon, ...]


@dataclass(frozen=True, slots=True)
class PolygonTarget:
    """Polygon outlines in firmware coordinate order and the active room, if known."""

    version: MapVersion
    polygon_id: str | None
    outlines: tuple[tuple[tuple[float, float], ...], ...] | None
    room_id: str | None
    room_name: str | None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class WaypointTarget:
    version: MapVersion
    waypoint_id: str


@dataclass(frozen=True, slots=True)
class TargetVisit(_TimedEvent):
    """A finished polygon or waypoint event, independent of room and zone visits."""

    target: PolygonTarget | WaypointTarget


@dataclass(frozen=True, slots=True)
class RoomTraversal(_TimedEvent):
    """A finished room crossing during travel, independent of cleaning visits.

    trip is the enclosing travel interval when exactly one matches.
    """

    version: MapVersion
    room_id: str | None
    name: str | None = None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)
    trip: MissionInterval | None = None

    @property
    def area_type(self) -> Literal[AreaType.ROOM]:
        """Classic reports region crossings independently of the destination."""
        return AreaType.ROOM


def _covered_time(
    intervals: Iterable[MissionInterval],
    start: datetime | None = None,
    end: datetime | None = None,
) -> timedelta:
    """Count the union of chronological intervals within the given bounds."""
    total = timedelta()
    cursor = start
    for interval in intervals:
        left = interval.started_at
        right = interval.ended_at
        if cursor is not None:
            left = max(left, cursor)
        if end is not None:
            right = min(right, end)
        if right > left:
            total += right - left
            cursor = right
    return total


def _net_elapsed(
    start: datetime, end: datetime, interruptions: Iterable[MissionInterval]
) -> timedelta:
    if end <= start:
        return timedelta()
    return end - start - _covered_time(interruptions, start, end)


@dataclass(frozen=True, slots=True)
class AreaCoverage:
    """Robot-reported square feet for a room or zone at this pass.

    Repeated passes can cover the same floor. The all-pass measurement is
    independent of the sum of individual passes and may be absent.
    """

    possible_sqft: int | None
    pass_sqft: int | None
    all_passes_sqft: int | None


@dataclass(frozen=True, slots=True)
class _Visit(_TimedEvent):
    version: MapVersion
    area_id: str
    status_code: VisitCode | int | None
    pass_count: int | None
    interruptions: tuple[MissionInterval, ...] = ()
    name: str | None = None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)
    coverage: AreaCoverage | None = None

    @property
    def status(self) -> VisitStatus | None:
        """Timeline status, or None for a missing or unrecognized status code."""
        match self.status_code:
            case VisitCode.FINISHED | VisitCode.INTERMEDIATE_PASS:
                return VisitStatus.COMPLETE
            case 2 | 3 | VisitCode.USER_CANCELLED | VisitCode.ROBOT_ABORTED:
                return VisitStatus.ERROR
            case VisitCode.REMOVED_FROM_AREA:
                return VisitStatus.UPCOMING
            case VisitCode.USER_SKIPPED | VisitCode.BLOCKED_OR_DEPRIORITIZED:
                return VisitStatus.SKIPPED
            case _:
                return None

    @property
    def travel_time(self) -> timedelta:
        """Reported travel within this visit, clipped to its boundaries."""
        return _covered_time(
            (i for i in self.interruptions if i.kind is IntervalKind.TRAVEL),
            self.started_at,
            self.ended_at,
        )

    @property
    def net_elapsed(self) -> timedelta:
        """Visit time outside finished interruptions, including mop services."""
        return _net_elapsed(self.started_at, self.ended_at, self.interruptions)


@dataclass(frozen=True, slots=True)
class RoomVisit(_Visit):
    """A visit to a room on a specific map version."""

    @property
    def room_id(self) -> str:
        return self.area_id


@dataclass(frozen=True, slots=True)
class ZoneVisit(_Visit):
    """A visit to a cleaning zone on a specific map version."""

    @property
    def zone_id(self) -> str:
        return self.area_id


@dataclass(frozen=True, slots=True, kw_only=True)
class _FinishedEvents:
    visits: tuple[RoomVisit | ZoneVisit, ...] | None = None
    intervals: tuple[MissionInterval, ...] | None = None
    room_traversals: tuple[RoomTraversal, ...] | None = None
    target_visits: tuple[TargetVisit, ...] | None = None
    command_events: tuple[CommandEvent, ...] | None = None
    plan_events: tuple[PlanEvent, ...] | None = None

    @property
    def room_visits(self) -> tuple[RoomVisit, ...] | None:
        if self.visits is None:
            return None
        return tuple(v for v in self.visits if isinstance(v, RoomVisit))

    @property
    def zone_visits(self) -> tuple[ZoneVisit, ...] | None:
        if self.visits is None:
            return None
        return tuple(v for v in self.visits if isinstance(v, ZoneVisit))

    def interval_time(self, kind: IntervalKind) -> timedelta | None:
        """Time covered by finished intervals of one kind, counting overlaps once."""
        if self.intervals is None:
            return None
        return _covered_time(i for i in self.intervals if i.kind == kind)

    @property
    def travel_time(self) -> timedelta | None:
        """Finished travel including trips between visits, counted once."""
        return self.interval_time(IntervalKind.TRAVEL)

    @property
    def bin_full_time(self) -> timedelta | None:
        """Time covered by finished full-bin events, or None without a report."""
        return self.interval_time(IntervalKind.BIN_FULL)

    @property
    def tank_empty_time(self) -> timedelta | None:
        """Time covered by finished empty-tank events, or None without a report."""
        return self.interval_time(IntervalKind.TANK_EMPTY)

    @property
    def localization_time(self) -> timedelta | None:
        """Time covered by finished tentative location and relocalization events."""
        if self.intervals is None:
            return None
        return _covered_time(
            i for i in self.intervals if i.localization is not None
        )

    @property
    def mop_service_time(self) -> timedelta | None:
        """Time covered by finished mop services, counting overlaps once."""
        if self.intervals is None:
            return None
        return _covered_time(
            i for i in self.intervals if i.service is not None
        )

    @property
    def last_error_event(self) -> MissionInterval | None:
        """Last finished error by start time, independent of the final fault."""
        return next(
            (
                event
                for event in reversed(self.intervals or ())
                if event.kind is IntervalKind.ERROR
            ),
            None,
        )

    @property
    def completed_visits_after_last_error(
        self,
    ) -> tuple[RoomVisit | ZoneVisit, ...] | None:
        """Completed visits starting strictly after the last finished error.

        None means the error or visit history is unavailable. An empty
        tuple does not rule out resuming a previously started visit.
        """
        error = self.last_error_event
        if error is None or self.visits is None:
            return None
        return tuple(
            visit
            for visit in self.visits
            if visit.started_at > error.ended_at
            and visit.status is VisitStatus.COMPLETE
        )

    @property
    def error_time(self) -> timedelta | None:
        """Time covered by finished error events, including any overlap with pauses."""
        return self.interval_time(IntervalKind.ERROR)

    @property
    def net_visit_time(self) -> timedelta | None:
        """Time in finished room and zone visits outside reported interruptions.

        Overlapping visits count once. A missing timeline gives None. An
        available timeline with no finished visits gives zero.
        """
        if self.visits is None:
            return None
        return net_visit_time(self.visits)


def net_visit_time(visits: Iterable[RoomVisit | ZoneVisit]) -> timedelta:
    """Count overlapping visits and interruptions once within a chronological report."""
    total = timedelta()
    cursor = None
    for visit in visits:
        start = visit.started_at
        if cursor is not None:
            start = max(start, cursor)
        if visit.ended_at > start:
            total += _net_elapsed(start, visit.ended_at, visit.interruptions)
            cursor = visit.ended_at
    return total


@dataclass(frozen=True, slots=True)
class MissionMapChanges:
    """One map revision with a usable change log, including unchanged revisions."""

    version: MapVersion
    added_space: bool
    robot_orientation_rad: float | None

    @property
    def rotated(self) -> bool:
        """Classic counts any reported robot orientation, including zero."""
        return self.robot_orientation_rad is not None


type WifiBars = Literal[0, 1, 2, 3, 4]


class WifiHistogram(NamedTuple):
    """Reported percentages of Wi-Fi samples, from four bars down to zero.

    Five zeros mean no samples. Statistics use the rounded percentages
    only when they total 100. They describe bar levels, not signal in dBm,
    physical coverage or the number of measurements.
    """

    four_bars: int
    three_bars: int
    two_bars: int
    one_bar: int
    zero_bars: int

    @property
    def dominant_percent(self) -> int | None:
        """Share of the most frequent bar level, including ties."""
        return max(self) if sum(self) == 100 else None

    @property
    def median_bars(self) -> float | None:
        """Midpoint of the two central ranks in the percentage distribution."""
        if sum(self) != 100:
            return None
        cumulative = tuple(accumulate(reversed(self)))
        return (bisect_left(cumulative, 50) + bisect_left(cumulative, 51)) / 2

    @property
    def standard_deviation_bars(self) -> float | None:
        """Population standard deviation of the reported bar levels."""
        if sum(self) != 100:
            return None
        mean = sum(i * share for i, share in enumerate(reversed(self))) / 100
        return sqrt(
            sum(
                (i - mean) ** 2 * share
                for i, share in enumerate(reversed(self))
            )
            / 100
        )


@dataclass(frozen=True, slots=True)
class Mission(_FinishedEvents):
    """One run with chronological area visits when final events are available.

    cleaning_minutes is Classic's whole-minute running counter, which can
    include travel. done_minutes is a separate counter excluded from duration_minutes.
    net_visit_time measures only recorded room and zone visits
    outside interruptions.

    outcome is the gateway result. outcome_code preserves its exact spelling
    and raw_outcome is the separate firmware result. completion_status
    applies Classic's history rules to the gateway result and pause ID.

    A fault can coexist with a completed outcome. A positive robot pause ID
    takes precedence over dock errors and remains available as error_code.
    Evacuation and teaming reports are None without a supplied history
    window and empty when the supplied window has no match.
    static_map_id identifies an associated static map. A requested_static_map_id
    alone does not establish that a map was returned.
    maps uses the service's persistent map list, or the detailed map records
    when that list is absent. robot_maps preserves the separate robot list.
    map_changes includes only versions with usable change logs, in report order.
    It is None when no change logs were available. Obstacle sensitivities
    describe the reported categories; None means absent.

    wifi_start_bars and wifi_end_bars are the first and last signal
    observations (0 to 4). wifi_histogram is None when unreported.
    wifi_channel is the mission channel number, not the current channel.
    A reported zero means channel lookup failed. No band is inferred.
    """

    number: int
    started_at: datetime | None
    reported_duration_minutes: int
    cleaning_minutes: int
    done_minutes: int
    reported_at: datetime
    error_code: int | None
    flags: MissionFlag
    initiator: MissionInitiator
    raw_initiator: str
    outcome: MissionOutcome
    outcome_code: str
    area_sqft: int | None
    dirt_events: int | None
    recharges: int | None
    evacuations: int | None
    raw_outcome: str
    started_on_dock: bool
    software_version: str
    maps: tuple[MapVersion, ...] | None
    wifi_histogram: WifiHistogram | None = None
    wifi_start_bars: WifiBars | None = None
    wifi_end_bars: WifiBars | None = None
    wifi_channel: int | None = None
    paused_minutes: int | None = None
    charging_minutes: int | None = None
    rescues: int | None = None
    robot_id: str | None = None
    command: MissionCommand | None = None
    mission_id: str | None = None
    ended_on_dock: bool | None = None
    tanks_used: int | None = None
    detected_pad: PadCategory | str | None = None
    fault: MissionFault | None = None
    evacuation_reports: tuple[EvacuationReport, ...] | None = None
    map_changes: tuple[MissionMapChanges, ...] | None = None
    static_map_id: str | None = None
    requested_static_map_id: str | None = None
    static_v4_map_ids: tuple[str, ...] | None = None
    robot_static_v4_map_ids: tuple[str, ...] | None = None
    robot_maps: tuple[MapVersion, ...] | None = None
    linked_mission_id: str | None = None
    teaming_reports: tuple[TeamingReport, ...] | None = None
    pass_overlap: PassOverlap | None = None
    obstacle_sensitivities: Mapping[str, ObstacleSensitivity] | None = field(
        default=None, hash=False
    )

    def _timeline_versions(self) -> Iterator[MapVersion]:
        """Yield the exact revisions of unnamed timeline locations."""
        for visit in self.visits or ():
            if visit.name is None:
                yield visit.version
        for plan in self.plan_events or ():
            if plan.map_version_id is not None and any(
                isinstance(t, PlannedArea) and t.name is None
                for t in plan.targets
            ):
                yield MapVersion(plan.map_id, plan.map_version_id)
        for crossing in self.room_traversals or ():
            if crossing.room_id is not None and crossing.name is None:
                yield crossing.version
        for target_visit in self.target_visits or ():
            target = target_visit.target
            if (
                isinstance(target, PolygonTarget)
                and target.room_id is not None
                and target.room_name is None
            ):
                yield target.version
        for interval in self.intervals or ():
            room = interval.discovered_room
            if room is not None and room.name is None:
                yield room.version
            travel = interval.travel
            if (
                travel is not None
                and travel.name is None
                and travel.version is not None
                and travel.area_id is not None
                and travel.area_type is not None
            ):
                yield travel.version

    def _commands(self) -> Iterator[MissionCommand]:
        if self.command is not None:
            yield self.command
        for event in self.command_events or ():
            yield event.command

    def unnamed_area_versions(self) -> Iterator[MapVersion]:
        """Exact map revisions that can name timeline or command targets."""
        yield from self._timeline_versions()
        for command in self._commands():
            version = command.historical_version(self.robot_id)
            if version is not None:
                yield version

    @property
    def has_unnamed_areas(self) -> bool:
        """Whether a map lookup could name a reported area on this robot."""
        return any(self._timeline_versions()) or any(
            command.needs_area_names(self.robot_id)
            for command in self._commands()
        )

    @property
    def has_associated_map(self) -> bool:
        """Whether the report has a static, V4 UMF or persistent map reference."""
        return bool(self.static_map_id or self.maps or self.static_v4_map_ids)

    @property
    def static_v4_map_id(self) -> str | None:
        """Last reported static V4 map ID, matching Classic's selection."""
        if not self.static_v4_map_ids:
            return None
        return self.static_v4_map_ids[-1]

    def linked_missions(
        self, history: Iterable["Mission"]
    ) -> tuple["Mission", ...]:
        """Match the reported source mission on this robot, keeping duplicate reports.

        A link without robot scope cannot be resolved safely.
        """
        if not self.robot_id or not self.linked_mission_id:
            return ()
        return tuple(
            mission
            for mission in history
            if mission.robot_id == self.robot_id
            and mission.mission_id == self.linked_mission_id
        )

    @property
    def estimated_distance_feet(self) -> float | None:
        """Travel inferred from the reported cleaning area."""
        return estimated_distance_feet(self.area_sqft)

    @property
    def evacuation_reported(self) -> bool | None:
        """Whether the supplied history window has any report, including failures."""
        return (
            None
            if self.evacuation_reports is None
            else bool(self.evacuation_reports)
        )

    @property
    def completion_status(self) -> MissionOutcome:
        """Classic's history classification, independent of dock report errors."""
        if self.outcome is MissionOutcome.INCOMPLETE:
            return MissionOutcome.INCOMPLETE_CAN_RETURN
        if self.outcome is not MissionOutcome.UNKNOWN and self.error_code in (
            17,
            19,
            29,
            32,
            41,
            42,
            48,
        ):
            return MissionOutcome.INCOMPLETE
        return self.outcome

    @property
    def duration_minutes(self) -> int:
        """Classic adds reported charging and pause time to running time."""
        return self.cleaning_minutes + sum(
            minutes
            for minutes in (self.charging_minutes, self.paused_minutes)
            if minutes is not None
        )


class MatchBasis(StrEnum):
    MISSION_ID = "mission_id"
    NUMBER_AND_START = "number_and_start"
    NUMBER_ONLY = "number_only"


@dataclass(frozen=True, slots=True)
class MissionReference:
    """Identifiers from one observation. A number alone can be reused."""

    robot_id: str
    number: int
    mission_id: str | None
    started_at: datetime | None = None

    @property
    def basis(self) -> MatchBasis:
        if self.mission_id:
            return MatchBasis.MISSION_ID
        if self.started_at is not None:
            return MatchBasis.NUMBER_AND_START
        return MatchBasis.NUMBER_ONLY

    def match_history(self, history: Iterable[Mission]) -> "MissionMatch":
        """Keep all matching rows in the order received."""
        if not self.robot_id:
            raise ValueError("Expected a robot ID")
        reports = (m for m in history if m.robot_id == self.robot_id)
        if self.basis is MatchBasis.MISSION_ID:
            matches = tuple(
                m for m in reports if m.mission_id == self.mission_id
            )
        else:
            matches = tuple(
                m
                for m in reports
                if m.number == self.number
                and (
                    self.started_at is None or m.started_at == self.started_at
                )
            )
        return MissionMatch(matches, self)


@dataclass(frozen=True, slots=True)
class MissionMatch:
    """History reports matching a robot's mission status or timeline.

    matches is empty while a report is unpublished or when every candidate
    conflicts with the reported identifiers. Repeated service reports and
    robot-number-only ambiguity remain separate entries.
    """

    matches: tuple[Mission, ...]
    reference: MissionReference | None

    @property
    def published(self) -> bool:
        """Whether at least one matching history report is available."""
        return bool(self.matches)

    @property
    def ambiguous(self) -> bool:
        """Whether more than one history report matches the run."""
        return len(self.matches) > 1

    @property
    def mission(self) -> Mission | None:
        """The report only when exactly one matches."""
        return self.matches[0] if len(self.matches) == 1 else None

    def reconcile(self, history: Iterable[Mission]) -> "MissionMatch":
        """Merge another window for this observation, keeping distinct reports.

        Equal reports collapse in first-seen order. Differing reports remain
        ambiguous, even with the same ID. Absence from a later window does
        not retract an earlier match. No completion time is inferred.
        """
        if self.reference is None:
            return self
        additional = self.reference.match_history(history)
        distinct: list[Mission] = []
        for report in chain(self.matches, additional.matches):
            if report not in distinct:
                distinct.append(report)
        return MissionMatch(tuple(distinct), self.reference)


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    """A current or planned event. Planned events may have no start time."""

    kind: IntervalKind | TimelineMarker
    raw_kind: str = field(kw_only=True)
    started_at: datetime | None
    version: MapVersion | None = None
    area_id: str | None = None
    name: str | None = None
    area_policy: AreaPolicy | None = field(default=None, kw_only=True)
    status_code: VisitCode | int | None = None
    pass_count: int | None = None
    travel: TravelDetails | None = None
    error_code: int | None = None
    coverage: AreaCoverage | None = None
    error_type: TimelineErrorType | int | None = None
    fault: MissionFault | None = None
    service: MopService | None = None
    localization: LocalizationDetails | None = None
    target: PolygonTarget | WaypointTarget | None = None
    plan: PlanEvent | None = None

    @property
    def area_type(self) -> AreaType | None:
        """Room or zone being cleaned, independent of travel destinations."""
        return _AREA_TYPES.get(self.kind)


@dataclass(frozen=True, slots=True)
class AreaPlan:
    """Remaining areas from the robot plan or the original request.

    The destination stays in the list while traveling. A requested target
    is not evidence of a visit. Order is significant only when ordered is true.
    """

    source: Literal["plan", "command"]
    map_id: str
    map_version_id: str | None
    user_map_version_id: str | None
    ordered: bool | None
    areas: tuple[PlannedArea, ...]


@dataclass(frozen=True, slots=True)
class CleaningTimeEstimate:
    """Cleaning minutes left for the mission and the room or zone in progress.

    Travel has no active area estimate. A matched estimate retains zero
    at the forecast boundary and becomes unknown after an overrun.
    """

    total_minutes: int | None
    active_area_minutes: int | None

    @property
    def updating(self) -> bool:
        """Classic marks a nonpositive mission forecast as updating."""
        return self.total_minutes is None or self.total_minutes == 0


@dataclass(frozen=True, slots=True)
class MissionTimeline(_FinishedEvents):
    """One robot report. Missing event lists are unknown.

    Event lists can be filtered independently of the recorded command.
    An empty tuple means the robot supplied a list with no matching events.
    future_events contains the explicit report. area_plan is the Classic
    provider's projection from plan events and the mission command.
    estimated_minutes_remaining counts cleaning time at the snapshot,
    excluding travel and servicing. None means unavailable or not requested.
    """

    robot_id: str
    number: int
    version: str
    command: MissionCommand | None
    current_events: tuple[TimelineEvent, ...] | None
    future_events: tuple[TimelineEvent, ...] | None
    area_plan: AreaPlan | None = None
    time_estimate: CleaningTimeEstimate | None = None
    mission_id: str | None = None

    @property
    def estimated_minutes_remaining(self) -> int | None:
        """Estimated cleaning minutes left across the current and upcoming areas."""
        return (
            None
            if self.time_estimate is None
            else self.time_estimate.total_minutes
        )

    def match_history(self, history: Iterable[Mission]) -> MissionMatch:
        """Find this robot's reports by mission ID or, when absent, number.

        A compact timeline can omit options recorded in the history command.
        Repeated reports stay separate, including on older numbered timelines.
        """
        return MissionReference(
            self.robot_id, self.number, self.mission_id
        ).match_history(history)

    @property
    def finish_event(self) -> TimelineEvent | None:
        """The robot's finish marker, independent of history publication."""
        return next(
            (
                event
                for event in self.current_events or ()
                if event.kind is TimelineMarker.FINISH
            ),
            None,
        )

    @property
    def active_command(self) -> MissionCommand | None:
        """The reported command until the timeline signals completion."""
        return self.command if self.finish_event is None else None

    @property
    def active_area_command(self) -> MissionCommand | None:
        """Targeted request with a current or upcoming area to estimate."""
        if not self.current_events:
            return None
        if self.area_plan is None and not any(
            event.area_type is not None for event in self.current_events
        ):
            return None
        command = self.active_command
        if (
            command is None
            or not command.targets
            or not command.map_id
            or not command.matches_robot(self.robot_id)
            or any(
                not isinstance(target.kind, AreaType)
                for target in command.targets
            )
        ):
            return None
        return command

    @property
    def _active_dock_event(self) -> TimelineEvent | None:
        trip = None
        for event in self.current_events or ():
            if event.kind in (IntervalKind.PAUSE, IntervalKind.CHARGING):
                return None
            if (
                trip is None
                and event.travel is not None
                and event.travel.destination is TravelDestination.DOCK
            ):
                trip = event
        return trip

    @property
    def active_dock_return(self) -> TravelDetails | None:
        """The current trip to the dock, unless paused or already charging."""
        event = self._active_dock_event
        return None if event is None else event.travel

    def docking_minutes(self, *, at: datetime) -> int | None:
        """Whole minutes since the active trip to the dock began."""
        if at.utcoffset() is None:
            raise ValueError("Expected a timezone-aware docking time")
        event = self._active_dock_event
        if event is None or event.started_at is None:
            return None
        elapsed = at.astimezone(UTC) - event.started_at
        return max(0, elapsed // timedelta(minutes=1))

    @property
    def active_map_versions(self) -> frozenset[MapVersion] | None:
        """Map revisions of open visits and crossings, excluding destinations.

        None means there was no current event list. An empty set means
        no such location was reported. Plans, map age and travel targets
        do not establish the robot's location.
        """
        if self.current_events is None:
            return None
        if self.finish_event is not None:
            return frozenset()
        versions: set[MapVersion] = set()
        for event in self.current_events:
            if event.version is not None:
                versions.add(event.version)
            if event.target is not None:
                versions.add(event.target.version)
        return frozenset(versions)

    @property
    def active_target(self) -> PlannedArea | None:
        """First active room or zone, including a travel destination."""
        for event in self.current_events or ():
            target = event.travel or event
            kind = target.area_type
            if kind is not None and target.area_id is not None:
                return PlannedArea(
                    kind,
                    target.area_id,
                    target.name,
                    area_policy=target.area_policy,
                )
        return None

    @property
    def current_interruption(self) -> TimelineEvent | None:
        """Newest active interruption in the robot's most-recent-first list."""
        for event in self.current_events or ():
            if (
                isinstance(event.kind, IntervalKind)
                or event.kind is TimelineMarker.UNKNOWN
            ):
                return event
        return None

    def remaining_cleaning_minutes(
        self, estimates: Iterable[TimeEstimate], *, at: datetime
    ) -> int | None:
        """Estimate minutes left for a targeted cleaning at an aware instant.

        Returns None when the timeline cannot be matched to a complete set
        of area estimates, or the active area has exceeded its estimate.
        """
        if at.utcoffset() is None:
            raise ValueError("Expected a timezone-aware estimate time")
        estimate = prepare_area_estimate(self)
        if estimate is None:
            return None
        result = estimate.calculate(estimates, at=at)
        return None if result is None else result.total_minutes


@dataclass(frozen=True, slots=True)
class _MatchedAreas:
    """The current visit and range of upcoming targets in a recorded command."""

    timeline: MissionTimeline
    command: MissionCommand
    first: int
    stop: int
    started_at: datetime | None

    def calculate(
        self, estimates: Iterable[TimeEstimate], *, at: datetime
    ) -> CleaningTimeEstimate | None:
        minutes = area_estimate_minutes(
            self.command, self.timeline.robot_id, estimates
        )
        if minutes is None:
            return None
        upcoming = sum(minutes[self.first : self.stop])
        if self.started_at is None:
            return CleaningTimeEstimate(upcoming, None)
        if at < self.started_at:
            return None
        elapsed = self._area_cleaning_minutes(self.started_at, at)
        if elapsed is None:
            return None
        current = minutes[self.first - 1] - elapsed
        if current < 0:
            return CleaningTimeEstimate(None, None)
        return CleaningTimeEstimate(current + upcoming, current)

    def _area_cleaning_minutes(
        self, start: datetime, at: datetime
    ) -> int | None:
        end = at.astimezone(UTC)
        elapsed = end - start
        for event in self.timeline.current_events or ():
            if event.kind is IntervalKind.PAUSE:
                if event.started_at is None:
                    return None
                elapsed -= max(timedelta(), end - max(start, event.started_at))
        # Classic deducts each event separately, even when events overlap.
        for finished in chain(
            self.timeline.intervals or (),
            self.timeline.visits or (),
            self.timeline.target_visits or (),
            self.timeline.room_traversals or (),
        ):
            left = max(start, finished.started_at)
            right = min(end, finished.ended_at)
            if left < right:
                elapsed -= right - left
        return max(0, elapsed // timedelta(minutes=1))


def prepare_area_estimate(timeline: MissionTimeline) -> _MatchedAreas | None:
    """Match the remaining plan to the requested areas before loading estimates."""
    command = timeline.active_area_command
    if command is None or not command.targets:
        return None
    requested = [(t.kind, t.area_id) for t in command.targets]
    first = stop = len(requested)
    plan = timeline.area_plan
    if plan is not None and plan.areas:
        if plan.map_id != command.map_id:
            return None
        upcoming = [(area.kind, area.area_id) for area in plan.areas]
        try:
            first = requested.index(upcoming[0])
        except ValueError:
            return None
        stop = first + len(upcoming)
        if requested[first:stop] != upcoming:
            return None

    start = None
    # Classic uses only future time when the plan starts at index zero.
    if first:
        for event in timeline.current_events or ():
            kind = event.area_type
            if kind is None:
                continue
            if (
                event.version is None
                or event.version.map_id != command.map_id
                or event.started_at is None
                or requested[first - 1] != (kind, event.area_id)
            ):
                return None
            start = event.started_at
            break
    return _MatchedAreas(timeline, command, first, stop, start)


class MapVersionFields(TypedDict):
    pmapId: str
    pmapvId: str


class _AreaIds(TypedDict, total=False):
    rid: str
    regionId: int | str
    zid: str


class _MappedArea(MapVersionFields, _AreaIds):
    """Area references on a specific persistent map revision."""


class VisitFields(_MappedArea):
    status: NotRequired[int]
    passCount: NotRequired[int]
    area: NotRequired[int]
    passArea: NotRequired[int]
    totalArea: NotRequired[int]


class PolygonFields(MapVersionFields):
    rid: str
    polyid: NotRequired[str]
    poly: NotRequired[list[list[list[float]]]]


class WaypointFields(MapVersionFields):
    wid: str


class TravelFields(_AreaIds, total=False):
    polyid: str
    wid: str
    dest: Required[str]
    reason: int
    status: int
    pmapId: str
    pmapvId: str


class _PlannedRoom(TypedDict):
    type: Literal["rid"]
    rid: str


class _PlannedZone(TypedDict):
    type: Literal["zid"]
    zid: str


class _PlannedPolygon(TypedDict):
    type: Literal["poly"]
    polyid: NotRequired[str]


type PlanTarget = _PlannedRoom | _PlannedZone | _PlannedPolygon


class PlanFields(TypedDict):
    pmapId: str
    pmapvId: NotRequired[str]
    type: str
    ordered: int
    upcoming: list[PlanTarget]


class TraversalFields(_MappedArea):
    type: str


class _TimelineError(TypedDict):
    value: int
    type: NotRequired[int]


class _Refill(TypedDict, total=False):
    frState: int
    flAmt: int
    error: int


class _PadWash(TypedDict, total=False):
    pwState: int
    flAmt: int
    error: int
    reason: int


class _PadDry(TypedDict, total=False):
    pdState: int
    error: int


class _WetOut(TypedDict, total=False):
    type: Required[int]
    status: int


class _Localization(TypedDict, total=False):
    pmapId: str
    pmapvId: str
    confPmapId: str
    confPmapvId: str


class TimelineEventFields(TypedDict, total=False):
    disc: _MappedArea
    cmd: CommandPayload
    poly: PolygonFields
    waypoint: WaypointFields
    reloc: _Localization
    tentativeLoc: _Localization
    refill: _Refill
    padWash: _PadWash
    padDry: _PadDry
    wetOut: _WetOut
    type: Required[str]
    ts: int
    ets: int
    room: VisitFields
    zone: VisitFields
    travel: TravelFields
    traversal: TraversalFields
    error: _TimelineError
    plan: PlanFields


class FinishedEventFields(TypedDict, total=False):
    finEvents: list[TimelineEventFields]


class TimelineReport(FinishedEventFields, total=False):
    nMssn: Required[int]
    mission_id: str
    timelineRequestId: int
    ver: Required[str]
    cmd: CommandPayload
    event: list[TimelineEventFields]
    futureEvents: list[TimelineEventFields]


class _HeaderChanges(TypedDict, total=False):
    robot_orientation_rad: float


class LayerChanges(TypedDict, total=False):
    regions: list[object]
    map_header: _HeaderChanges


class _ChangeLog(TypedDict, total=False):
    adds: LayerChanges
    changes: LayerChanges
    deletes: LayerChanges


class _LayerDeltas(TypedDict, total=False):
    changelog: _ChangeLog


class MissionMapFields(TypedDict):
    pmap_id: str
    pmapv_id: str
    umf_layer_deltas: NotRequired[_LayerDeltas]


type _PersistentMaps = dict[str, str] | list[dict[str, str]]


class HistoryRecord(TypedDict, total=False):
    wlBars: list[int]
    startEndWlBars: list[WifiBars]
    wifiChannel: int
    nMssn: Required[int]
    startTime: int | None
    timestamp: Required[int]
    missionId: str
    linked_mssn_id: str
    initiator: Required[str]
    eDock: bool | Literal[0, 1]
    dockedAtStart: Required[bool]
    flags: Required[int]
    doneM: Required[int]
    numTanks: int
    detectedPad: str
    rankOverlap: int
    odoaFeats: dict[str, int]
    softwareVer: Required[str]
    durationM: Required[int]
    runM: Required[int]
    pauseM: int | None
    pauseId: Required[int | None]
    saves: int | None
    chrgM: int | None
    sqft: int | None
    dirt: int | None
    chrgs: int | None
    evacs: int | None
    done: Required[str]
    done_raw: Required[str]
    map_id: str | None
    map_id_req: str | None
    v4maps: list[str] | None
    v4maps_robot: list[str] | None
    pmaps: _PersistentMaps | None
    pmaps_robot: _PersistentMaps | None
    pmaps_info: list[MissionMapFields] | None
    cmd: CommandPayload
    timeline: FinishedEventFields | None


def _area_key(area: _AreaIds, kind: str) -> tuple[AreaType, str] | None:
    if kind == "zone" and "zid" in area:
        return AreaType.ZONE, area["zid"]
    if kind != "room":
        return None
    if "rid" in area:
        return AreaType.ROOM, area["rid"]
    if "regionId" not in area:
        return None
    legacy = area["regionId"]
    if isinstance(legacy, str):
        return AreaType.ROOM, legacy
    # San Marino and Wichita 2.0.0 timelines write an integer.
    if type(legacy) is not int:
        raise TypeError("Expected a string or integer region ID")
    return AreaType.ROOM, str(legacy)


class _EventFault(TypedDict, total=False):
    error_code: int
    error_type: TimelineErrorType | int | None
    fault: MissionFault | None


def _event_error(
    event: TimelineEventFields, model: SkuType | None
) -> _EventFault:
    if event["type"] != "error":
        return {}
    if "error" not in event:
        raise ValueError("Missing timeline error details")
    error = event["error"]
    code = error["value"]
    kind = error.get("type")
    if kind is not None and kind in TimelineErrorType:
        kind = TimelineErrorType(kind)
    return _EventFault(
        error_code=code,
        error_type=kind,
        fault=reported_fault(code, model),
    )


def _discovered_room(
    event: TimelineEventFields, maps: dict[MapVersion, SmartMap]
) -> DiscoveredRoom | None:
    if event["type"] != "disc" or "disc" not in event:
        return None
    raw = event["disc"]
    version = MapVersion(raw["pmapId"], raw["pmapvId"])
    key = _area_key(raw, "room")
    if key is None:
        return None
    return DiscoveredRoom(
        version, key[1], **area_details(maps.get(version), *key)
    )


def _read_localization(
    event: TimelineEventFields,
) -> LocalizationDetails | None:
    if "reloc" in event:
        raw = event["reloc"]
    elif "tentativeLoc" in event:
        raw = event["tentativeLoc"]
    else:
        return None
    return LocalizationDetails(
        raw.get("pmapId"),
        raw.get("pmapvId"),
        raw.get("confPmapId"),
        raw.get("confPmapvId"),
    )


def _read_service(event: TimelineEventFields) -> MopService | None:
    if "refill" in event:
        refill = event["refill"]
        return MopService(
            dock_state=read_dock_state(refill.get("frState")),
            error_code=refill.get("error"),
            raw_fluid_amount=refill.get("flAmt"),
        )
    if "padWash" in event:
        wash = event["padWash"]
        return MopService(
            dock_state=read_dock_state(wash.get("pwState")),
            error_code=wash.get("error"),
            raw_fluid_amount=wash.get("flAmt"),
            wash_reason=wash.get("reason"),
        )
    if "padDry" in event:
        dry = event["padDry"]
        return MopService(
            dock_state=read_dock_state(dry.get("pdState")),
            error_code=dry.get("error"),
        )
    if event["type"] == IntervalKind.PAD_WETTING:
        if "wetOut" not in event:
            raise ValueError("Missing timeline pad wetting details")
        wet = event["wetOut"]
        return MopService(
            wetting_type=wet["type"],
            wetting_status=wet.get("status"),
        )
    return None


def _polygon_room_id(polygon: PolygonFields) -> str | None:
    # AreaClean writes -1 when no region is active.
    room = polygon["rid"]
    return None if room == "-1" else room


def _read_target(
    event: TimelineEventFields, maps: dict[MapVersion, SmartMap]
) -> PolygonTarget | WaypointTarget:
    if event["type"] == "waypoint":
        if "waypoint" not in event:
            raise ValueError("Missing timeline waypoint details")
        waypoint = event["waypoint"]
        return WaypointTarget(
            MapVersion(waypoint["pmapId"], waypoint["pmapvId"]),
            waypoint["wid"],
        )
    if "poly" not in event:
        raise ValueError("Missing timeline polygon details")
    polygon = event["poly"]
    version = MapVersion(polygon["pmapId"], polygon["pmapvId"])
    room_id = _polygon_room_id(polygon)
    details = area_details(maps.get(version), AreaType.ROOM, room_id)
    return PolygonTarget(
        version,
        polygon.get("polyid"),
        read_polygon_outlines(polygon["poly"]) if "poly" in polygon else None,
        room_id,
        details["name"],
        area_policy=details["area_policy"],
    )


def _read_travel(
    event: TimelineEventFields, maps: dict[MapVersion, SmartMap]
) -> TravelDetails | None:
    if event["type"] != "travel" or "travel" not in event:
        return None
    raw = event["travel"]
    destination = raw["dest"]
    if destination in TravelDestination:
        destination = TravelDestination(destination)
    status = raw.get("status")
    reason = raw.get("reason")
    for code in (status, reason):
        if code is not None and type(code) is not int:
            raise TypeError("Expected an integer travel code")
    key = _area_key(raw, destination)
    area_id = None if key is None else key[1]
    if destination == TravelDestination.POLYGON and "polyid" in raw:
        area_id = raw["polyid"]
    elif destination == TravelDestination.WAYPOINT and "wid" in raw:
        area_id = raw["wid"]
    version = None
    smart_map = None
    if "pmapId" in raw and "pmapvId" in raw:
        version = MapVersion(raw["pmapId"], raw["pmapvId"])
        smart_map = maps.get(version)
    return TravelDetails(
        destination,
        TravelStatus(status)
        if status is not None and status in TravelStatus
        else status,
        reason,
        version,
        area_id,
        **area_details(smart_map, None if key is None else key[0], area_id),
    )


def _map_versions(
    smart_maps: Iterable[SmartMap], robot_id: str | None
) -> dict[MapVersion, SmartMap]:
    versions: dict[MapVersion, SmartMap] = {}
    for smart_map in smart_maps:
        if not smart_map.matches_robot(robot_id):
            continue
        existing = versions.setdefault(smart_map.version, smart_map)
        if not existing.same_revision(smart_map):
            raise ValueError("Conflicting records for one map version")
    return versions


class _AreaFields(AreaDetails):
    version: MapVersion
    area_id: str
    status_code: VisitCode | int | None
    pass_count: int | None
    coverage: AreaCoverage | None


def _area_coverage(area: VisitFields) -> AreaCoverage | None:
    possible = area.get("area")
    covered = area.get("passArea")
    total = area.get("totalArea")
    if possible is None and covered is None and total is None:
        return None
    for value in (possible, covered, total):
        if value is not None and type(value) is not int:
            raise TypeError("Expected integer square feet for area coverage")
    return AreaCoverage(possible, covered, total)


def _visit_area(event: TimelineEventFields) -> VisitFields:
    if event["type"] == "room" and "room" in event:
        return event["room"]
    if event["type"] == "zone" and "zone" in event:
        return event["zone"]
    raise ValueError("Missing timeline area details")


def _event_area(
    event: TimelineEventFields, maps: dict[MapVersion, SmartMap]
) -> _AreaFields:
    area = _visit_area(event)
    key = _area_key(area, event["type"])
    if key is None:
        raise ValueError("Missing timeline area ID")
    status = area.get("status")
    if status is not None and type(status) is not int:
        raise TypeError("Expected an integer area status")
    passes = area.get("passCount")
    if passes is not None and type(passes) is not int:
        raise TypeError("Expected an integer pass count")
    version = MapVersion(area["pmapId"], area["pmapvId"])
    return _AreaFields(
        version=version,
        area_id=key[1],
        **area_details(maps.get(version), *key),
        status_code=VisitCode(status)
        if status is not None and status in VisitCode
        else status,
        pass_count=passes,
        coverage=_area_coverage(area),
    )


class _Crossing(AreaDetails):
    version: MapVersion
    area_id: str | None


def _traversed_room(
    event: TimelineEventFields, maps: dict[MapVersion, SmartMap]
) -> _Crossing | None:
    if "traversal" not in event or event["traversal"]["type"] != "region":
        return None
    raw = event["traversal"]
    version = MapVersion(raw["pmapId"], raw["pmapvId"])
    key = _area_key(raw, "room")
    room_id = None if key is None else key[1]
    return _Crossing(
        version=version,
        area_id=room_id,
        **area_details(maps.get(version), AreaType.ROOM, room_id),
    )


def _mission_time(seconds: int) -> datetime:
    if type(seconds) is not int:
        raise TypeError("Expected an integer mission timestamp")
    return datetime.fromtimestamp(seconds, UTC)


def _open_events(
    events: list[TimelineEventFields] | None,
    maps: dict[MapVersion, SmartMap],
    model: SkuType | None,
) -> tuple[TimelineEvent, ...] | None:
    if events is None:
        return None
    result: list[TimelineEvent] = []
    for event in events:
        raw = event["type"]
        ts = event.get("ts")
        start = None if ts is None else _mission_time(ts)
        kind: IntervalKind | TimelineMarker
        if raw in IntervalKind:
            kind = IntervalKind(raw)
        elif raw in TimelineMarker:
            kind = TimelineMarker(raw)
        else:
            kind = TimelineMarker.UNKNOWN
        if kind in (TimelineMarker.ROOM, TimelineMarker.ZONE):
            item = TimelineEvent(
                kind, start, raw_kind=raw, **_event_area(event, maps)
            )
        elif kind in (TimelineMarker.POLYGON, TimelineMarker.WAYPOINT):
            item = TimelineEvent(
                kind, start, raw_kind=raw, target=_read_target(event, maps)
            )
        elif kind is TimelineMarker.PLAN:
            item = TimelineEvent(
                kind,
                start,
                raw_kind=raw,
                plan=_read_plan(_plan_fields(event), start, maps),
            )
        elif kind is TimelineMarker.TRAVERSAL:
            room = _traversed_room(event, maps)
            item = (
                TimelineEvent(kind, start, raw_kind=raw, **room)
                if room is not None
                else TimelineEvent(kind, start, raw_kind=raw)
            )
        else:
            item = TimelineEvent(
                kind,
                start,
                raw_kind=raw,
                travel=_read_travel(event, maps),
                service=_read_service(event),
                localization=_read_localization(event),
                **_event_error(event, model),
            )
        result.append(item)
    return tuple(result)


class _FinishedFields(TypedDict):
    visits: tuple[RoomVisit | ZoneVisit, ...] | None
    intervals: tuple[MissionInterval, ...] | None
    room_traversals: tuple[RoomTraversal, ...] | None
    target_visits: tuple[TargetVisit, ...] | None
    command_events: tuple[CommandEvent, ...] | None
    plan_events: tuple[PlanEvent, ...] | None


def _read_timeline(
    timeline: FinishedEventFields | None,
    maps: dict[MapVersion, SmartMap],
    model: SkuType | None,
    robot_id: str | None,
) -> _FinishedFields:
    if timeline is None or "finEvents" not in timeline:
        return _FinishedFields(
            visits=None,
            intervals=None,
            room_traversals=None,
            target_visits=None,
            command_events=None,
            plan_events=None,
        )

    areas: list[tuple[TimelineEventFields, datetime, datetime]] = []
    crossings: list[tuple[_Crossing, datetime, datetime]] = []
    command_events: list[CommandEvent] = []
    plans: list[PlanEvent] = []
    target_visits: list[TargetVisit] = []
    intervals: list[MissionInterval] = []
    events: list[tuple[datetime, TimelineEventFields]] = []
    for event in timeline["finEvents"]:
        kind = event["type"]
        if (
            kind not in _AREA_TYPES
            and kind not in ("traversal", "poly", "waypoint", "cmd", "plan")
            and kind not in IntervalKind
        ):
            continue
        if "ts" not in event:
            raise ValueError("Missing finished event start time")
        start = _mission_time(event["ts"])
        if kind == "plan":
            plans.append(_read_plan(_plan_fields(event), start, maps))
        else:
            events.append((start, event))
    for start, event in sorted(events, key=lambda pair: pair[0]):
        kind = event["type"]
        if kind == "cmd":
            if "cmd" not in event:
                raise ValueError("Missing timeline command details")
            raw_command = event["cmd"]
            command = read_command(
                raw_command, robot_id=robot_id, smart_maps=maps.values()
            )
            command_events.append(CommandEvent(start, command))
            continue
        if "ets" not in event:
            raise ValueError("Missing finished event end time")
        end = _mission_time(event["ets"])
        if end < start:
            raise ValueError("Mission event ends before it starts")
        if kind in _AREA_TYPES:
            areas.append((event, start, end))
        elif kind in ("poly", "waypoint"):
            target_visits.append(
                TargetVisit(
                    _read_target(event, maps), started_at=start, ended_at=end
                )
            )
        elif kind == "traversal":
            room = _traversed_room(event, maps)
            if room is not None:
                crossings.append((room, start, end))
        else:
            intervals.append(
                MissionInterval(
                    IntervalKind(kind),
                    started_at=start,
                    ended_at=end,
                    travel=_read_travel(event, maps),
                    service=_read_service(event),
                    discovered_room=_discovered_room(event, maps),
                    localization=_read_localization(event),
                    **_event_error(event, model),
                )
            )

    visits: list[RoomVisit | ZoneVisit] = []
    for event, start, end in areas:
        visit_type: type[RoomVisit | ZoneVisit]
        visit_type = RoomVisit if event["type"] == "room" else ZoneVisit
        visits.append(
            visit_type(
                **_event_area(event, maps),
                started_at=start,
                ended_at=end,
                interruptions=tuple(
                    interval
                    for interval in intervals
                    if interval.started_at < end and interval.ended_at > start
                ),
            )
        )
    traversals: list[RoomTraversal] = []
    for room, start, end in crossings:
        trips = [
            interval
            for interval in intervals
            if interval.kind is IntervalKind.TRAVEL
            and interval.started_at <= start
            and end <= interval.ended_at
            and (
                interval.travel is None
                or interval.travel.version in (None, room["version"])
            )
        ]
        traversals.append(
            RoomTraversal(
                version=room["version"],
                room_id=room["area_id"],
                started_at=start,
                ended_at=end,
                name=room["name"],
                area_policy=room["area_policy"],
                trip=trips[0] if len(trips) == 1 else None,
            )
        )
    return _FinishedFields(
        visits=tuple(visits),
        intervals=tuple(intervals),
        room_traversals=tuple(traversals),
        target_visits=tuple(target_visits),
        command_events=tuple(command_events),
        plan_events=tuple(plans),
    )


def _remaining_areas(
    targets: list[PlannedArea],
    anchor: tuple[AreaType, str] | None,
    traveling: bool,
) -> tuple[PlannedArea, ...]:
    if anchor is None:
        return tuple(targets)
    for index, target in enumerate(targets):
        if (target.kind, target.area_id) == anchor:
            return tuple(targets[index if traveling else index + 1 :])
    return ()


def _plan_fields(event: TimelineEventFields) -> PlanFields:
    if "plan" not in event:
        raise ValueError("Missing timeline plan details")
    return event["plan"]


def _read_plan(
    plan: PlanFields, start: datetime | None, maps: dict[MapVersion, SmartMap]
) -> PlanEvent:
    if type(plan["ordered"]) is not int:
        raise TypeError("Invalid timeline area plan")
    map_id = plan["pmapId"]
    revision = plan.get("pmapvId")
    floor = (
        None if revision is None else maps.get(MapVersion(map_id, revision))
    )
    targets: list[PlannedArea | PlannedPolygon] = []
    for item in plan["upcoming"]:
        if item["type"] == "poly":
            targets.append(PlannedPolygon(item.get("polyid")))
            continue
        if item["type"] == "rid":
            kind, key = AreaType.ROOM, item["rid"]
        else:
            kind, key = AreaType.ZONE, item["zid"]
        targets.append(
            PlannedArea(kind, key, **area_details(floor, kind, key))
        )
    code = plan["type"]
    return PlanEvent(
        start,
        PlanKind(code) if code in PlanKind else code,
        map_id,
        revision,
        plan["ordered"] != 0,
        tuple(targets),
    )


def _area_plan(
    report: TimelineReport,
    robot_id: str,
    command: MissionCommand | None,
    current: tuple[TimelineEvent, ...] | None,
    finished: tuple[PlanEvent, ...] | None,
) -> AreaPlan | None:
    active = (event.plan for event in current or () if event.plan is not None)
    selected = next(
        (
            p
            for p in chain(active, finished or ())
            if p.map_version_id is not None
        ),
        None,
    )
    anchor = None
    anchor_map = None
    traveling = False
    for event in chain(
        report.get("event") or (), report.get("finEvents") or ()
    ):
        kind = event["type"]
        if kind == "fin":
            return None
        if anchor is not None:
            continue
        area: VisitFields | TravelFields
        if kind in _AREA_TYPES:
            area = _visit_area(event)
        elif kind == "travel" and "travel" in event:
            area = event["travel"]
            kind = area["dest"]
        else:
            continue
        if "pmapId" in area and "pmapvId" in area:
            anchor = _area_key(area, kind)
            if anchor is not None:
                anchor_map = area["pmapId"]
                traveling = event["type"] == "travel"

    if selected is not None and anchor_map in (None, selected.map_id):
        targets = [t for t in selected.targets if isinstance(t, PlannedArea)]
        areas = _remaining_areas(targets, anchor, traveling)
        if areas:
            return AreaPlan(
                source="plan",
                map_id=selected.map_id,
                map_version_id=selected.map_version_id,
                user_map_version_id=None,
                ordered=selected.ordered,
                areas=areas,
            )

    if (
        command is None
        or not command.matches_robot(robot_id)
        or not command.map_id
        or not command.user_map_version_id
        or not command.targets
        or anchor_map not in (None, command.map_id)
    ):
        return None
    targets = [
        PlannedArea(t.kind, t.area_id, t.name, area_policy=t.area_policy)
        for t in command.targets
        if isinstance(t.kind, AreaType)
    ]
    areas = _remaining_areas(targets, anchor, traveling)
    if not areas:
        return None
    return AreaPlan(
        source="command",
        map_id=command.map_id,
        map_version_id=None,
        user_map_version_id=command.user_map_version_id,
        ordered=command.ordered,
        areas=areas,
    )


def timeline_has_map_references(report: TimelineReport, robot_id: str) -> bool:
    """Whether the requested timeline refers to areas that maps can name."""
    if "cmd" in report and command_needs_area_names(report["cmd"], robot_id):
        return True
    selected = None
    finished = False
    for event in chain(
        report.get("event") or (), report.get("finEvents") or ()
    ):
        kind = event["type"]
        if kind == "fin":
            finished = True
        elif kind == "plan" and selected is None:
            plan = _plan_fields(event)
            if "pmapvId" in plan:
                selected = plan
        elif kind == "cmd" and "cmd" in event:
            if command_needs_area_names(event["cmd"], robot_id):
                return True
        elif _event_has_area(event):
            return True
    if (
        not finished
        and selected is not None
        and any(t["type"] in ("rid", "zid") for t in selected["upcoming"])
    ):
        return True
    return any(
        _event_has_area(event) for event in report.get("futureEvents") or ()
    )


def _event_has_area(event: TimelineEventFields) -> bool:
    kind = event["type"]
    if kind == "disc":
        return "disc" in event and _area_key(event["disc"], "room") is not None
    if kind == "poly" and "poly" in event:
        return _polygon_room_id(event["poly"]) is not None
    if kind == "traversal" and "traversal" in event:
        crossing = event["traversal"]
        return (
            crossing["type"] == "region"
            and _area_key(crossing, "room") is not None
        )
    if kind == "travel" and "travel" in event:
        travel = event["travel"]
        return (
            "pmapId" in travel
            and "pmapvId" in travel
            and _area_key(travel, travel["dest"]) is not None
        )
    return kind in _AREA_TYPES


def parse_mission_timeline(
    report: TimelineReport,
    *,
    robot_id: str,
    sku: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> MissionTimeline:
    """Read a Classic timeline report, keeping current and planned events in source order."""
    if type(report["nMssn"]) is not int:
        raise TypeError("Expected an integer mission number")
    versions = _map_versions(smart_maps, robot_id)
    model = classify_sku(sku) if sku is not None else None
    finished = _read_timeline(report, versions, model, robot_id)
    raw_command = report.get("cmd")
    command = (
        None
        if raw_command is None or raw_command == {}
        else read_command(
            raw_command, robot_id=robot_id, smart_maps=versions.values()
        )
    )
    current = _open_events(report.get("event"), versions, model)
    return MissionTimeline(
        robot_id=robot_id,
        number=report["nMssn"],
        mission_id=report.get("mission_id"),
        version=report["ver"],
        command=command,
        **finished,
        current_events=current,
        future_events=_open_events(
            report.get("futureEvents"), versions, model
        ),
        area_plan=_area_plan(
            report, robot_id, command, current, finished["plan_events"]
        ),
    )


def _static_map_ids(raw: list[str] | None) -> tuple[str, ...] | None:
    return tuple(raw) if raw is not None else None


def _persistent_maps(
    raw: _PersistentMaps | None,
) -> tuple[MapVersion, ...] | None:
    if raw is None:
        return None
    rows = [raw] if isinstance(raw, dict) else raw
    versions: list[MapVersion] = []
    for row in rows:
        for map_id, version_id in row.items():
            versions.append(MapVersion(map_id, version_id))
    return tuple(versions)


def _mission_maps(
    rows: list[MissionMapFields] | None,
) -> tuple[
    tuple[MapVersion, ...] | None, tuple[MissionMapChanges, ...] | None
]:
    if rows is None:
        return None, None
    versions: list[MapVersion] = []
    changes: list[MissionMapChanges] = []
    for row in rows:
        version = MapVersion(row["pmap_id"], row["pmapv_id"])
        versions.append(version)
        layer = row.get("umf_layer_deltas")
        if not isinstance(layer, dict):
            continue
        log = layer.get("changelog")
        if not isinstance(log, dict):
            continue
        added = log.get("adds")
        changed = log.get("changes")
        if (
            not isinstance(added, dict)
            or not isinstance(changed, dict)
            or not isinstance(log.get("deletes"), dict)
        ):
            continue
        added_space = any(
            isinstance(regions, list) and bool(regions)
            for regions in (added.get("regions"), changed.get("regions"))
        )
        header = changed.get("map_header")
        orientation = (
            header.get("robot_orientation_rad")
            if isinstance(header, dict)
            else None
        )
        changes.append(
            MissionMapChanges(
                version,
                added_space,
                orientation if type(orientation) in (int, float) else None,
            )
        )
    return tuple(versions), tuple(changes) if changes else None


type _AreaNames = dict[tuple[AreaType, str], str | None]


@dataclass(slots=True)
class HistoricalNames:
    """Keep only area labels across a window of archived map revisions."""

    by_version: dict[MapVersion, _AreaNames] = field(default_factory=dict)

    def add(self, floor: "MapGeometry") -> None:
        names: _AreaNames = {
            (AreaType.ROOM, key): room.name
            for key, room in floor.rooms.items()
        }
        if floor.zones is not None:
            names.update(
                ((AreaType.ZONE, key), zone.name)
                for key, zone in floor.zones.items()
            )
        self.by_version[floor.version] = names

    def resolve(
        self, command: MissionCommand, robot_id: str | None
    ) -> MissionCommand:
        version = command.historical_version(robot_id)
        if version is None or command.targets is None:
            return command
        names = self.by_version[version]
        targets: list[AreaTarget] = []
        for target in command.targets:
            if target.name is None and isinstance(target.kind, AreaType):
                label = names.get((target.kind, target.area_id))
                if label is not None:
                    target = replace(target, name=label)
            targets.append(target)
        return replace(command, targets=tuple(targets))


def name_mission_areas(
    mission: Mission, versions: dict[MapVersion, SmartMap] | HistoricalNames
) -> Mission:
    """Apply active map details or fill missing names from historical geometry."""

    def lookup(
        version: MapVersion,
        kind: AreaType,
        area_id: str | None,
        name: str | None,
        policy: AreaPolicy | None,
    ) -> AreaDetails | None:
        if area_id is None:
            return None
        if not isinstance(versions, HistoricalNames):
            floor = versions.get(version)
            return (
                None if floor is None else area_details(floor, kind, area_id)
            )
        if name is not None:
            return None
        label = versions.by_version[version].get((kind, area_id))
        if label is None:
            return None
        return AreaDetails(name=label, area_policy=policy)

    visits = mission.visits
    intervals = mission.intervals
    crossings = mission.room_traversals
    targets = mission.target_visits
    # Visits and traversals share interval objects, including duplicate reports.
    replacements: dict[int, MissionInterval] = {}
    if intervals:
        for interval in intervals:
            room = interval.discovered_room
            if room is not None:
                details = lookup(
                    room.version,
                    AreaType.ROOM,
                    room.room_id,
                    room.name,
                    room.area_policy,
                )
                if details is not None:
                    replacements[id(interval)] = replace(
                        interval, discovered_room=replace(room, **details)
                    )
                continue
            travel = interval.travel
            if travel is None or travel.version is None:
                continue
            kind = travel.area_type
            if kind is None:
                continue
            details = lookup(
                travel.version,
                kind,
                travel.area_id,
                travel.name,
                travel.area_policy,
            )
            if details is None:
                continue
            replacements[id(interval)] = replace(
                interval, travel=replace(travel, **details)
            )
        if replacements:
            intervals = tuple(
                replacements.get(id(item), item) for item in intervals
            )

    if visits:
        updated: list[RoomVisit | ZoneVisit] = []
        for visit in visits:
            interruptions = visit.interruptions
            if replacements:
                interruptions = tuple(
                    replacements.get(id(item), item) for item in interruptions
                )
            kind = (
                AreaType.ROOM
                if isinstance(visit, RoomVisit)
                else AreaType.ZONE
            )
            details = lookup(
                visit.version,
                kind,
                visit.area_id,
                visit.name,
                visit.area_policy,
            )
            if details is not None:
                visit = replace(visit, interruptions=interruptions, **details)
            elif replacements:
                visit = replace(visit, interruptions=interruptions)
            updated.append(visit)
        visits = tuple(updated)

    if crossings:
        resolved_crossings: list[RoomTraversal] = []
        for crossing in crossings:
            trip = replacements.get(id(crossing.trip), crossing.trip)
            details = lookup(
                crossing.version,
                AreaType.ROOM,
                crossing.room_id,
                crossing.name,
                crossing.area_policy,
            )
            if details is not None:
                crossing = replace(crossing, trip=trip, **details)
            elif trip is not crossing.trip:
                crossing = replace(crossing, trip=trip)
            resolved_crossings.append(crossing)
        crossings = tuple(resolved_crossings)

    if targets:
        resolved_targets: list[TargetVisit] = []
        for item in targets:
            polygon = item.target
            if isinstance(polygon, PolygonTarget):
                details = lookup(
                    polygon.version,
                    AreaType.ROOM,
                    polygon.room_id,
                    polygon.room_name,
                    polygon.area_policy,
                )
                if details is not None:
                    polygon = replace(
                        polygon,
                        room_name=details["name"],
                        area_policy=details["area_policy"],
                    )
                    item = replace(item, target=polygon)
            resolved_targets.append(item)
        targets = tuple(resolved_targets)

    def resolve_plan(plan: PlanEvent) -> PlanEvent:
        if plan.map_version_id is None:
            return plan
        version = MapVersion(plan.map_id, plan.map_version_id)
        named: list[PlannedArea | PlannedPolygon] = []
        for target in plan.targets:
            if isinstance(target, PlannedArea):
                details = lookup(
                    version,
                    target.kind,
                    target.area_id,
                    target.name,
                    target.area_policy,
                )
                if details is not None:
                    target = replace(target, **details)
            named.append(target)
        return replace(plan, targets=tuple(named))

    def resolve(command: MissionCommand) -> MissionCommand:
        if isinstance(versions, HistoricalNames):
            return versions.resolve(command, mission.robot_id)
        return command.with_area_names(
            versions.values(),
            robot_id=mission.robot_id,
            preserve_unmatched=True,
        )

    command = mission.command
    if command is not None:
        command = resolve(command)
    events = mission.command_events
    if events:
        events = tuple(
            replace(event, command=resolve(event.command)) for event in events
        )
    return replace(
        mission,
        visits=visits,
        intervals=intervals,
        room_traversals=crossings,
        target_visits=targets,
        command=command,
        command_events=events,
        plan_events=None
        if mission.plan_events is None
        else tuple(resolve_plan(p) for p in mission.plan_events),
    )


def name_history_areas(
    missions: list[Mission], smart_maps: Iterable[SmartMap], *, robot_id: str
) -> list[Mission]:
    """Reuse one map index for the robot's history window."""
    versions = _map_versions(smart_maps, robot_id)
    if not versions:
        return missions
    return [
        name_mission_areas(mission, versions)
        if mission.robot_id == robot_id and mission.has_unnamed_areas
        else mission
        for mission in missions
    ]


def join_mission_details(
    mission: Mission,
    *,
    sku: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
    dock_history: DockHistory | None = None,
    teaming_reports: Iterable[TeamingReport] | None = None,
) -> Mission:
    """Join supplied names and reports onto an existing mission report.

    Matching smart maps update names and policies for visits, travel,
    room crossings, polygon rooms and command targets. Other revisions keep
    their values. Supplied dock and teaming windows replace the mission's
    report collections; omitted windows preserve existing values. Supply sku
    to reclassify faults with the same model-specific rules as history reads.
    """
    versions = _map_versions(smart_maps, mission.robot_id)
    if versions:
        mission = name_mission_areas(mission, versions)
    reports = mission.evacuation_reports
    if dock_history is not None:
        reports = dock_history.reports_for(mission)
    teams = mission.teaming_reports
    if teaming_reports is not None:
        by_team = teaming_reports_by_mission(teaming_reports, mission.robot_id)
        teams = by_team.get(mission.number, ())

    fault = mission.fault
    if sku is not None or (
        dock_history is not None
        and (mission.error_code is None or mission.error_code <= 0)
    ):
        fault = reported_fault(
            mission.error_code,
            classify_sku(sku) if sku is not None else None,
            reports,
        )
    if (
        reports is mission.evacuation_reports
        and teams is mission.teaming_reports
        and fault == mission.fault
    ):
        return mission
    return replace(
        mission,
        evacuation_reports=reports,
        teaming_reports=teams,
        fault=fault,
    )


def parse_mission_history(
    records: list[HistoryRecord],
    *,
    robot_id: str | None = None,
    sku: str | None = None,
    dock_history: DockHistory | None = None,
    teaming_reports: Iterable[TeamingReport] | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> list[Mission]:
    """Read newest reports first, preserving duplicates and source order for ties.

    Each call decodes one response window. The app reader stores -1 when
    startTime is absent. Either case leaves started_at unknown.
    Visit names require a matching robot and map version.
    Supply the SKU for model-specific history fault numbers. Dock and team
    reports match by robot ID and mission number within the supplied window.
    """

    versions = _map_versions(smart_maps, robot_id)
    model = classify_sku(sku) if sku is not None else None
    by_mission = (
        None
        if dock_history is None
        else dock_history.reports_by_mission(robot_id)
    )
    teams = (
        None
        if teaming_reports is None
        else teaming_reports_by_mission(teaming_reports, robot_id)
    )
    missions: list[Mission] = []
    for row in records:
        start = row.get("startTime")
        docked = row.get("eDock")
        static_map = row.get("map_id")
        requested_map = row.get("map_id_req")
        static_v4_maps = _static_map_ids(row.get("v4maps"))
        robot_static_v4_maps = _static_map_ids(row.get("v4maps_robot"))
        info_versions, map_changes = _mission_maps(row.get("pmaps_info"))
        maps = _persistent_maps(row.get("pmaps"))
        reports = (
            None if by_mission is None else by_mission.get(row["nMssn"], ())
        )
        error = row["pauseId"]
        start_bars = end_bars = None
        if "startEndWlBars" in row:
            start_bars, end_bars = row["startEndWlBars"]
        finished = _read_timeline(
            row.get("timeline"), versions, model, robot_id
        )
        missions.append(
            Mission(
                robot_id=robot_id,
                command=read_command(
                    row["cmd"], robot_id=robot_id, smart_maps=versions.values()
                )
                if "cmd" in row
                else None,
                number=row["nMssn"],
                mission_id=row.get("missionId"),
                linked_mission_id=row.get("linked_mssn_id"),
                started_at=(
                    None
                    if start is None or start == -1
                    else _mission_time(start)
                ),
                reported_at=_mission_time(row["timestamp"]),
                raw_initiator=row["initiator"],
                initiator=read_mission_initiator(row["initiator"]),
                started_on_dock=row["dockedAtStart"],
                ended_on_dock=None if docked is None else bool(docked),
                flags=MissionFlag(row["flags"]),
                done_minutes=row["doneM"],
                tanks_used=row.get("numTanks"),
                detected_pad=PadCategory.from_report(row.get("detectedPad")),
                pass_overlap=PassOverlap.preset(row.get("rankOverlap")),
                obstacle_sensitivities=read_obstacle_sensitivities(
                    row.get("odoaFeats")
                ),
                software_version=row["softwareVer"],
                reported_duration_minutes=row["durationM"],
                cleaning_minutes=row["runM"],
                area_sqft=row.get("sqft"),
                dirt_events=row.get("dirt"),
                wifi_histogram=WifiHistogram(*row["wlBars"])
                if "wlBars" in row
                else None,
                wifi_start_bars=start_bars,
                wifi_end_bars=end_bars,
                wifi_channel=row.get("wifiChannel"),
                recharges=row.get("chrgs"),
                evacuations=row.get("evacs"),
                outcome=MissionOutcome.from_report(row["done"]),
                outcome_code=row["done"],
                paused_minutes=row.get("pauseM"),
                charging_minutes=row.get("chrgM"),
                **finished,
                error_code=error,
                evacuation_reports=reports,
                teaming_reports=None
                if teams is None
                else teams.get(row["nMssn"], ()),
                fault=reported_fault(error, model, reports),
                rescues=row.get("saves"),
                raw_outcome=row["done_raw"],
                static_map_id=static_map,
                requested_static_map_id=requested_map,
                static_v4_map_ids=static_v4_maps,
                robot_static_v4_map_ids=robot_static_v4_maps,
                maps=info_versions if maps is None else maps,
                robot_maps=_persistent_maps(row.get("pmaps_robot")),
                map_changes=map_changes,
            )
        )
    missions.sort(key=lambda m: m.reported_at, reverse=True)
    return missions
