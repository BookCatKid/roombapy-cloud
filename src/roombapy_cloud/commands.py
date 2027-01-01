"""Classic mission requests and recorded commands."""

from calendar import Day
from collections.abc import Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time
from enum import IntEnum, StrEnum
from typing import NotRequired, Protocol, Self, TypedDict, final, override

from .account import AccountRobot
from .maps import (
    AreaPolicy,
    MapVersion,
    Room,
    SmartMap,
    Zone,
    matching_map,
    read_polygon_outlines,
)
from .modes import ObstacleAvoidance, OperatingMode, read_operating_mode
from .pads import (
    PadWetness,
    PassOverlap,
    read_wetness_level,
)
from .preferences import CleaningPasses, CleaningPreferences, VacuumPower
from .profiles import SuctionLevel


class CommandName(StrEnum):
    """Recorded actions, including robot-generated events and schedule slots.

    Use Control or DockControl for actions the client can send.
    """

    NONE = "none"
    CLEAN = "clean"
    QUICK = "quick"
    SPOT = "spot"
    DOCK = "dock"
    START = "start"
    PAUSE = "pause"
    RESUME = "resume"
    STOP = "stop"
    WAKE = "wake"
    RESET = "reset"
    FIND = "find"
    WIPE = "wipe"
    PATCH = "patch"
    DOWNLOAD_PACKAGE = "dlpkg"
    RECHARGE = "rechrg"
    SLEEP = "sleep"
    OFF = "off"
    EVACUATE = "evac"
    REFILL = "flrefill"
    STOP_REFILL = "stopflrefill"
    QUERY_DOCK = "querydock"
    START_DO_NOT_DISTURB = "start_dnd"
    STOP_DO_NOT_DISTURB = "stop_dnd"
    TRAIN = "train"
    TIDY_UP = "tidy"
    SKIP = "skip"
    WASH_PAD = "washpad"
    STOP_PAD_WASH = "stoppadwash"
    DRY_PAD = "drypad"
    STOP_PAD_DRY = "stoppaddry"
    FLUSH_SLUICE = "flushsluice"
    STOP_EVACUATION = "stopevac"
    USER_INTERFACE = "ui"
    ADD_ROBOT_START = "addrobotstart"
    ADD_ROBOT_DONE = "addrobotdone"
    UNKNOWN = "unknown"


class CommandEventType(StrEnum):
    """Event attached to a recorded command, when present."""

    USER_PREFERENCE = "userPref"
    UNKNOWN = "unknown"


class MissionInitiator(StrEnum):
    """Source of a mission, as classified by the Classic app."""

    ALEXA = "alexa"
    ALI_GENIE = "ali_genie"
    CLOUD = "cloud"
    GOOGLE = "google"
    IFTTT = "ifttt"
    AUTOMATION = "automation"
    INTERNAL = "internal"
    LOCAL_APP = "local_app"
    MANUAL = "manual"
    REMOTE_APP = "remote_app"
    SCHEDULE = "schedule"
    SHELL = "shell"
    SIRI = "siri"
    TEAMING = "teaming"
    UNKNOWN = "unknown"


_MISSION_INITIATORS = {
    "alexa": MissionInitiator.ALEXA,
    "alismart": MissionInitiator.ALI_GENIE,
    "cloud": MissionInitiator.CLOUD,
    "google": MissionInitiator.GOOGLE,
    "ifttt": MissionInitiator.IFTTT,
    "iftttc": MissionInitiator.AUTOMATION,
    "internal": MissionInitiator.INTERNAL,
    "localApp": MissionInitiator.LOCAL_APP,
    "manual": MissionInitiator.MANUAL,
    "rmtApp": MissionInitiator.REMOTE_APP,
    "schedule": MissionInitiator.SCHEDULE,
    "shell": MissionInitiator.SHELL,
    "siri": MissionInitiator.SIRI,
    "team": MissionInitiator.TEAMING,
}


def read_mission_initiator(value: str) -> MissionInitiator:
    return _MISSION_INITIATORS.get(value, MissionInitiator.UNKNOWN)


class ScheduleTiming(Protocol):
    """Timing fields shared with a typed robot schedule entry."""

    @property
    def enabled(self) -> bool: ...

    @property
    def repeats_weekly(self) -> bool: ...

    @property
    def days(self) -> frozenset[Day]: ...

    @property
    def local_time(self) -> time: ...


class ScheduledCommand(ScheduleTiming, Protocol):
    def validate_daily(self) -> None: ...


@dataclass(frozen=True, slots=True)
class MissionParameters:
    """Options recorded for a command or one area, without inherited defaults."""

    operating_mode: OperatingMode | None
    two_pass: bool | None
    automatic_passes_disabled: bool | None
    carpet_boost: bool | None
    high_vacuum: bool | None
    careful_drive: bool | None
    scrub: bool | None
    disposable_pad_wetness: PadWetness | int | None
    reusable_pad_wetness: PadWetness | int | None
    team_id: str | None = field(repr=False)
    pad_plate_wetness: PadWetness | int | None = None
    suction_level: SuctionLevel | int | None = None
    ignore_keep_out_zones: bool | None = None
    timebox_minutes: int | None = None
    obstacle_avoidance: ObstacleAvoidance | int | None = None
    additional_mapping: bool | None = None
    has_unknown_options: bool = False
    edge_cleaning: bool | None = None
    pad_wash_area_sqft: int | None = None
    wash_pad_after_region: bool | None = None
    pass_overlap: PassOverlap | int | None = None
    pause_on_dirty_pad: bool | None = None
    pause_on_full_bin: bool | None = None

    @property
    def passes(self) -> CleaningPasses | None:
        return CleaningPasses.explicit(
            self.two_pass, self.automatic_passes_disabled
        )

    @property
    def vacuum_power(self) -> VacuumPower | None:
        pair = self.carpet_boost, self.high_vacuum
        return VacuumPower(pair) if pair in VacuumPower else None


class _Team(TypedDict):
    team_id: str


class CleaningFields(TypedDict, total=False):
    gentleMode: int
    odoaMode: int
    suctionLevel: int


def read_suction_level(fields: CleaningFields) -> SuctionLevel | int | None:
    if "suctionLevel" not in fields:
        return None
    value = fields["suctionLevel"]
    if type(value) is not int:
        raise TypeError("Expected an integer suction level")
    return SuctionLevel(value) if value in SuctionLevel else value


def read_obstacle_avoidance(
    fields: CleaningFields,
) -> ObstacleAvoidance | int | None:
    if "odoaMode" not in fields:
        return None
    value = fields["odoaMode"]
    if type(value) is not int:
        raise TypeError("Expected an integer obstacle avoidance mode")
    return ObstacleAvoidance(value) if value in ObstacleAvoidance else value


def read_careful_drive(fields: CleaningFields) -> bool | None:
    if "gentleMode" not in fields:
        return None
    value = fields["gentleMode"]
    if type(value) is not int:
        raise TypeError("Expected a numeric careful drive setting")
    return value != 0


@final
class _PlateWetness(TypedDict):
    padPlate: int


@final
class _PairedWetness(TypedDict):
    disposable: int
    reusable: int


class CommandParameters(CleaningFields, total=False):
    operatingMode: int
    twoPass: bool
    noAutoPasses: bool
    carpetBoost: bool
    vacHigh: bool
    swScrub: int
    padWetness: _PairedWetness | _PlateWetness
    team: _Team
    noKOZ: int
    timebox: int
    learnOneMore: int
    openOnly: bool
    binPause: bool
    padWashArea: int
    padWashAfter: int
    rankOverlap: int
    padDirtyPause: int


def _read_switch(code: int | None) -> bool | None:
    return code == 1 if code in (0, 1) else None


def read_parameters(
    raw: CommandParameters | None, *, region: bool = False
) -> MissionParameters | None:
    if raw is None:
        return None
    for key, value in raw.items():
        if (
            key
            in (
                "twoPass",
                "noAutoPasses",
                "carpetBoost",
                "vacHigh",
                "openOnly",
                "binPause",
            )
            and type(value) is not bool
        ):
            raise TypeError(f"Expected a boolean mission parameter: {key}")
        if (
            key
            in ("swScrub", "noKOZ", "timebox", "padWashArea", "padWashAfter")
            and type(value) is not int
        ):
            raise TypeError(f"Expected an integer mission parameter: {key}")
    overlap = None
    pause = None
    if region:
        overlap = PassOverlap.percentage(raw.get("rankOverlap"))
    elif (code := raw.get("padDirtyPause")) in (0, 1):
        pause = code == 1
    scrub = _read_switch(raw.get("swScrub"))
    ignore_keep_out_zones = _read_switch(raw.get("noKOZ"))
    additional_mapping = _read_switch(raw.get("learnOneMore"))
    wash_after_region = _read_switch(raw.get("padWashAfter"))
    team = raw.get("team")
    wetness = raw.get("padWetness")
    disposable = reusable = plate = None
    unknown_wetness = False
    if wetness is not None:
        if "padPlate" in wetness:
            plate = read_wetness_level(wetness["padPlate"])
            fields = _PlateWetness.__annotations__
        else:
            disposable = read_wetness_level(wetness["disposable"])
            reusable = read_wetness_level(wetness["reusable"])
            fields = _PairedWetness.__annotations__
        unknown_wetness = bool(wetness.keys() - fields.keys())
    avoidance = read_obstacle_avoidance(raw)
    unknown_fields = raw.keys() - CommandParameters.__annotations__.keys()
    if region:
        # Smart Clean examples include scrub, which CommandDefParams ignores.
        unknown_fields.discard("scrub")
    unknown = (
        (
            avoidance is not None
            and not isinstance(avoidance, ObstacleAvoidance)
        )
        or unknown_fields
        or ("swScrub" in raw and scrub is None)
        or ("noKOZ" in raw and ignore_keep_out_zones is None)
        or ("learnOneMore" in raw and additional_mapping is None)
        or ("padWashAfter" in raw and wash_after_region is None)
        or ("padDirtyPause" in raw and pause is None)
        or ("rankOverlap" in raw and overlap is None)
        or unknown_wetness
        or (team is not None and team.keys() - _Team.__annotations__.keys())
    )
    return MissionParameters(
        operating_mode=read_operating_mode(raw.get("operatingMode")),
        two_pass=raw.get("twoPass"),
        automatic_passes_disabled=raw.get("noAutoPasses"),
        carpet_boost=raw.get("carpetBoost"),
        high_vacuum=raw.get("vacHigh"),
        careful_drive=read_careful_drive(raw),
        obstacle_avoidance=avoidance,
        scrub=scrub,
        team_id=None if team is None else team["team_id"],
        ignore_keep_out_zones=ignore_keep_out_zones,
        timebox_minutes=raw.get("timebox"),
        additional_mapping=additional_mapping,
        # Classic inverts openOnly only for persistent settings.
        edge_cleaning=raw.get("openOnly"),
        pause_on_full_bin=raw.get("binPause"),
        pad_wash_area_sqft=raw.get("padWashArea"),
        wash_pad_after_region=wash_after_region,
        pass_overlap=overlap,
        pause_on_dirty_pad=pause,
        has_unknown_options=bool(unknown),
        disposable_pad_wetness=disposable,
        reusable_pad_wetness=reusable,
        pad_plate_wetness=plate,
        suction_level=read_suction_level(raw),
    )


class AreaType(StrEnum):
    ROOM = "rid"
    ZONE = "zid"


def _needs_area_names(
    robot_id: str | None,
    owner: str | None,
    map_id: str | None,
    kinds: Iterable[str | None],
) -> bool:
    return (
        bool(map_id)
        and owner in (None, robot_id)
        and any(kind in AreaType for kind in kinds)
    )


@dataclass(frozen=True, slots=True)
class AreaTarget:
    """One map target. Preferences apply to new runs, parameters to recorded runs.

    Map names and area policies are excluded from command equality.
    """

    area_id: str
    kind: AreaType | str | None
    parameters: MissionParameters | None = None
    preferences: CleaningPreferences | None = field(default=None, kw_only=True)
    area_policy: AreaPolicy | None = field(
        default=None, compare=False, kw_only=True
    )
    name: str | None = field(
        default=None, repr=False, compare=False, kw_only=True
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Cleaning:
    """One newly authored robot command. Omit map and targets for the whole home."""

    robot: AccountRobot = field(repr=False)
    smart_map: SmartMap | None = field(default=None, repr=False)
    targets: tuple[AreaTarget, ...] = ()
    tag_ids: frozenset[str] = field(default=frozenset(), repr=False)
    ordered: bool = False
    preferences: CleaningPreferences | None = None

    @classmethod
    def for_home(
        cls,
        robot: AccountRobot,
        *,
        preferences: CleaningPreferences | None = None,
    ) -> Self:
        """Prepare a whole-home cleaning without a map or areas."""
        return cls(robot=robot, preferences=preferences)

    @classmethod
    def for_areas(
        cls,
        robot: AccountRobot,
        areas: Sequence[Room | Zone],
        *,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
    ) -> Self:
        """Prepare a targeted cleaning for a favorite or team."""
        floor, targets = selected_areas(areas)
        validate_map(robot, floor)
        return cls(
            robot=robot,
            smart_map=floor,
            targets=targets,
            ordered=ordered,
            preferences=preferences,
        )


def selected_areas(
    areas: Sequence[Room | Zone],
) -> tuple[SmartMap, tuple[AreaTarget, ...]]:
    if not areas:
        raise ValueError("Select at least one room or zone")
    targets: list[AreaTarget] = []
    for area in areas:
        if not area.smart_map.same_revision(areas[0].smart_map):
            raise ValueError("Select areas from one map revision")
        targets.append(
            AreaTarget(
                area.area_id,
                AreaType.ROOM if isinstance(area, Room) else AreaType.ZONE,
                preferences=area.preferences,
                name=area.name,
            )
        )
    return areas[0].smart_map, tuple(targets)


class SmartCleanModification(IntEnum):
    UNMODIFIED = 0
    USER_MODIFIED = 1


@dataclass(frozen=True, slots=True)
class CommandPolygon:
    """A requested polygon in the command's map coordinate system."""

    polygon_id: str = field(repr=False)
    outlines: tuple[tuple[tuple[float, float], ...], ...] = field(repr=False)

    @override
    def __repr__(self) -> str:
        return (
            f"CommandPolygon(vertices={sum(map(len, self.outlines))}, "
            f"rings={len(self.outlines)})"
        )


@dataclass(frozen=True, slots=True)
class MissionCommand:
    """Recorded request, independent of the robot's actual visits.

    raw_name and raw_event retain the original strings for unknown values.
    A missing event is None.
    """

    name: CommandName
    raw_name: str
    robot_id: str | None = field(default=None, repr=False)
    favorite_id: str | None = field(default=None, repr=False)
    map_id: str | None = field(default=None, repr=False)
    user_map_version_id: str | None = field(default=None, repr=False)
    ordered: bool | None = None
    select_all: bool | None = None
    targets: tuple[AreaTarget, ...] | None = None
    timestamp: datetime | None = None
    initiator: MissionInitiator | None = None
    raw_initiator: str | None = None
    event: CommandEventType | None = None
    raw_event: str | None = None
    map_version_id: str | None = field(default=None, repr=False)
    command_id: str | None = field(default=None, repr=False)
    parameters: MissionParameters | None = None
    smart_clean_id: str | None = field(default=None, repr=False)
    smart_clean_modified: SmartCleanModification | int | None = None
    linked_mission_id: str | None = field(default=None, repr=False)
    polygons: tuple[CommandPolygon, ...] | None = None
    tag_ids: frozenset[str] = field(default=frozenset(), repr=False)

    def matches_robot(self, robot_id: str) -> bool:
        """An unscoped command belongs to the robot that reported it."""
        return self.robot_id in (None, robot_id)

    def needs_area_names(self, robot_id: str | None) -> bool:
        """Whether this robot's maps can name missing room or zone targets."""
        return _needs_area_names(
            robot_id,
            self.robot_id,
            self.map_id,
            (
                target.kind
                for target in self.targets or ()
                if target.name is None
            ),
        )

    def historical_version(self, robot_id: str | None) -> MapVersion | None:
        """Exact revision for unnamed targets without a user edit constraint."""
        if (
            self.map_id is None
            or self.map_version_id is None
            or self.user_map_version_id is not None
            or not self.needs_area_names(robot_id)
        ):
            return None
        return MapVersion(self.map_id, self.map_version_id)

    def with_area_names(
        self,
        smart_maps: Iterable[SmartMap],
        *,
        robot_id: str | None = None,
        preserve_unmatched: bool = False,
    ) -> Self:
        """Resolve targets, optionally retaining details for absent revisions."""
        if not self.targets:
            return self
        floor = None
        if robot_id is None or self.matches_robot(robot_id):
            floor = matching_map(
                smart_maps,
                robot_id=self.robot_id
                if self.robot_id is not None
                else robot_id,
                map_id=self.map_id,
                map_version_id=self.map_version_id,
                user_map_version_id=self.user_map_version_id,
            )
        if floor is None and (
            preserve_unmatched
            or all(
                target.name is None and target.area_policy is None
                for target in self.targets
            )
        ):
            return self
        return replace(
            self,
            targets=tuple(
                replace(
                    target, **area_details(floor, target.kind, target.area_id)
                )
                for target in self.targets
            ),
        )


class CommandRegion(TypedDict):
    region_id: str
    type: NotRequired[str]
    params: NotRequired[CommandParameters]


class _CommandPolygon(TypedDict):
    id: str
    poly: list[list[list[float]]]


class CommandPayload(TypedDict, total=False):
    linked_mssn_id: str
    id_multipolys: list[_CommandPolygon]
    id: str
    command: str
    time: int
    initiator: str
    event: str
    pmapv_id: str
    robot_id: str
    favorite_id: str
    smart_clean_id: str
    smart_clean_modified: int
    pmap_id: str
    user_pmapv_id: str
    ordered: int
    select_all: bool
    regions: list[CommandRegion]
    params: CommandParameters


def command_needs_area_names(command: CommandPayload, robot_id: str) -> bool:
    """Decide whether to load maps before decoding a recorded command."""
    return _needs_area_names(
        robot_id,
        command.get("robot_id"),
        command.get("pmap_id"),
        (region.get("type") for region in command.get("regions", ())),
    )


def _encode_preferences(
    robot: AccountRobot,
    preferences: CleaningPreferences | None,
    *,
    smart_clean_region: bool = False,
) -> CommandParameters:
    if preferences is None:
        return {}
    cap = robot.capabilities
    params: CommandParameters = {}
    if preferences.passes is not None:
        passes = robot.mission_pass_options
        if passes is None or preferences.passes not in passes:
            raise ValueError(
                "Explicit pass selection is unsupported or unknown"
            )
        params["twoPass"], params["noAutoPasses"] = preferences.passes.value
    if preferences.vacuum_power is not None:
        if cap.supports_mission_vacuum_power is not True:
            raise ValueError(
                "Mission vacuum power selection is unsupported or unknown"
            )
        params["carpetBoost"], params["vacHigh"] = (
            preferences.vacuum_power.value
        )
    if preferences.careful_drive is not None:
        if cap.supports_mission_careful_drive is not True:
            raise ValueError("Mission careful drive is unsupported or unknown")
        params["gentleMode"] = int(preferences.careful_drive)
    mode = preferences.operating_mode
    if mode is not None:
        modes = robot.cleaning_mode_options
        if modes is None or mode not in modes:
            raise ValueError(
                "Cleaning mode selection is unsupported or unknown"
            )
        if (
            mode == OperatingMode.MOPPING
            and preferences.vacuum_power is not None
        ):
            raise ValueError("Vacuum power requires vacuuming")
        params["operatingMode"] = int(mode)
    if preferences.pad_wetness is not None or preferences.scrub is not None:
        # Smart Clean vacuum regions can retain a pad level.
        if mode == OperatingMode.VACUUMING and (
            not smart_clean_region or preferences.scrub is not None
        ):
            raise ValueError("Pad settings require mopping")
        if cap.supports_mission_mode_selection and mode is None:
            raise ValueError(
                "Choose a cleaning mode with mopping for pad settings"
            )
    if preferences.pad_wetness is not None:
        if cap.supports_mission_pad_wetness is not True:
            raise ValueError("Mission pad wetness is unsupported or unknown")
        level = int(preferences.pad_wetness)
        params["padWetness"] = {"disposable": level, "reusable": level}
    if preferences.scrub is not None:
        if cap.supports_mission_scrub is not True:
            raise ValueError("Mission scrubbing is unsupported or unknown")
        params["swScrub"] = int(preferences.scrub)
    return params


def start_command(
    robot: AccountRobot, preferences: CleaningPreferences | None
) -> CommandPayload:
    command: CommandPayload = {"command": "start"}
    params = _encode_preferences(robot, preferences)
    if params:
        command["params"] = params
    return command


def require_persistent_maps(robot: AccountRobot) -> None:
    if robot.capabilities.supports_persistent_maps is not True:
        raise ValueError("Persistent maps are unsupported or unknown")


def validate_map(robot: AccountRobot, smart_map: SmartMap) -> None:
    require_persistent_maps(robot)
    if not smart_map.matches_robot(robot.robot_id):
        raise ValueError("Map does not match the robot")
    if not smart_map.version.map_id or not smart_map.version.version_id:
        raise ValueError("Expected a map ID and active version")


def validate_selection(
    robot: AccountRobot,
    smart_map: SmartMap,
    ordered: bool,
) -> None:
    validate_map(robot, smart_map)
    if ordered and robot.capabilities.supports_room_ordering is not True:
        raise ValueError("Room ordering support is required")


def validate_rooms(
    robot: AccountRobot,
    smart_map: SmartMap,
    room_ids: Sequence[str],
    ordered: bool,
) -> None:
    validate_selection(robot, smart_map, ordered)
    if isinstance(room_ids, str) or not room_ids:
        raise ValueError("Expected a nonempty sequence of room IDs")
    for room in room_ids:
        if not room.isascii() or not room.isdecimal():
            raise ValueError("Expected a decimal room ID")
        if smart_map.rooms is None or room not in smart_map.rooms:
            raise ValueError("Room missing from the selected map version")


def room_command(
    robot: AccountRobot,
    smart_map: SmartMap,
    room_ids: Sequence[str],
    ordered: bool,
) -> CommandPayload:
    validate_rooms(robot, smart_map, room_ids, ordered)
    return {
        "command": CommandName.CLEAN.value,
        "ordered": int(ordered),
        "regions": [{"region_id": room} for room in room_ids],
        "pmap_id": smart_map.version.map_id,
        "pmapv_id": smart_map.version.version_id,
    }


def cleaning_command(
    cleaning: Cleaning, *, smart_clean_region: bool = False
) -> CommandPayload:
    robot = cleaning.robot
    if not robot.robot_id:
        raise ValueError("Expected a robot ID")
    smart_map = cleaning.smart_map
    if smart_map is None:
        if cleaning.targets or cleaning.tag_ids or cleaning.ordered:
            raise ValueError("Cleaning targets require a smart map")
        return start_command(robot, cleaning.preferences)
    validate_selection(robot, smart_map, cleaning.ordered)
    if not cleaning.targets and not cleaning.tag_ids:
        raise ValueError("Select at least one room, zone or tag")
    if not smart_map.user_map_version_id:
        raise ValueError("Expected a user map version for area cleaning")
    regions: list[CommandRegion] = []
    for target in cleaning.targets:
        if target.parameters is not None:
            raise ValueError("Recorded area parameters cannot be sent")
        if target.kind is AreaType.ROOM:
            areas = smart_map.rooms
        elif target.kind is AreaType.ZONE:
            if robot.capabilities.supports_clean_zones is not True:
                raise ValueError("Cleaning zone support is required")
            areas = smart_map.zones
        else:
            raise ValueError("Expected a room or cleaning zone")
        if not target.area_id or areas is None or target.area_id not in areas:
            raise ValueError("Area missing from the selected map version")
        region: CommandRegion = {
            "region_id": target.area_id,
            "type": target.kind.value,
        }
        params = _encode_preferences(
            robot, target.preferences, smart_clean_region=smart_clean_region
        )
        if params:
            region["params"] = params
        regions.append(region)
    regions.extend(
        CommandRegion(type="tag", region_id=tag_id)
        for tag_id in sorted(cleaning.tag_ids)
    )
    return {
        **start_command(robot, cleaning.preferences),
        "ordered": int(cleaning.ordered),
        "regions": regions,
        "pmap_id": smart_map.version.map_id,
        "user_pmapv_id": smart_map.user_map_version_id,
    }


def team_command(command: CommandPayload, team_id: str) -> CommandPayload:
    """Link a primary command to one action without changing other starts."""
    params: CommandParameters = (
        command["params"].copy() if "params" in command else {}
    )
    params["team"] = {"team_id": team_id}
    return {**command, "params": params}


class AreaDetails(TypedDict):
    name: str | None
    area_policy: AreaPolicy | None


def area_details(
    smart_map: SmartMap | None,
    kind: AreaType | str | None,
    area_id: str | None,
) -> AreaDetails:
    if smart_map is None or area_id is None or not isinstance(kind, AreaType):
        return AreaDetails(name=None, area_policy=None)
    if kind is AreaType.ROOM:
        names, policies = smart_map.rooms, smart_map.room_policies
    else:
        names, policies = smart_map.zones, smart_map.zone_policies
    return AreaDetails(
        name=None if names is None else names.get(area_id),
        area_policy=None if policies is None else policies.get(area_id),
    )


def read_command(
    raw: CommandPayload,
    *,
    robot_id: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> MissionCommand:
    if "command" not in raw:
        raise TypeError("Expected a command name")
    name = raw["command"]
    source = raw.get("initiator")
    raw_event = raw.get("event")
    event = None
    if raw_event is not None:
        event = (
            CommandEventType(raw_event)
            if raw_event in CommandEventType
            else CommandEventType.UNKNOWN
        )
    targets = None
    tags: set[str] = set()
    if "regions" in raw:
        areas: list[AreaTarget] = []
        for region in raw["regions"]:
            kind = region.get("type")
            if kind == "tag":
                tags.add(region["region_id"])
                continue
            if kind is not None and kind in AreaType:
                kind = AreaType(kind)
            areas.append(
                AreaTarget(
                    region["region_id"],
                    kind,
                    read_parameters(region.get("params"), region=True),
                )
            )
        targets = tuple(areas)
    ordered = raw.get("ordered")
    if ordered is not None and type(ordered) is not int:
        raise TypeError("Expected an integer ordering flag")
    if "select_all" in raw and type(raw["select_all"]) is not bool:
        raise TypeError("Expected a boolean select-all flag")
    timestamp = raw.get("time")
    if timestamp is not None and type(timestamp) is not int:
        raise TypeError("Expected integer command time in seconds")
    smart_id = raw.get("smart_clean_id")
    modified = raw.get("smart_clean_modified")
    if modified is not None:
        if type(modified) is not int:
            raise TypeError(
                "Expected an integer Smart Clean modification code"
            )
        if modified in SmartCleanModification:
            modified = SmartCleanModification(modified)
    polygons: list[CommandPolygon] | None = None
    if "id_multipolys" in raw:
        polygons = []
        for polygon in raw["id_multipolys"]:
            polygons.append(
                CommandPolygon(
                    polygon["id"], read_polygon_outlines(polygon["poly"])
                )
            )
    command = MissionCommand(
        name=CommandName(name) if name in CommandName else CommandName.UNKNOWN,
        raw_name=name,
        linked_mission_id=raw.get("linked_mssn_id"),
        polygons=None if polygons is None else tuple(polygons),
        smart_clean_id=smart_id,
        smart_clean_modified=modified,
        command_id=raw.get("id"),
        parameters=read_parameters(raw.get("params")),
        timestamp=None
        if timestamp is None
        else datetime.fromtimestamp(timestamp, UTC),
        raw_initiator=source,
        initiator=None if source is None else read_mission_initiator(source),
        event=event,
        raw_event=raw_event,
        map_version_id=raw.get("pmapv_id"),
        robot_id=raw.get("robot_id"),
        favorite_id=raw.get("favorite_id"),
        map_id=raw.get("pmap_id"),
        user_map_version_id=raw.get("user_pmapv_id"),
        ordered=None if ordered is None else ordered != 0,
        select_all=raw.get("select_all"),
        targets=targets,
        tag_ids=frozenset(tags),
    )
    return command.with_area_names(smart_maps, robot_id=robot_id)


class SelectionIssueKind(StrEnum):
    MAP_MISSING = "map_missing"
    REVISION_CHANGED = "revision_changed"
    AREA_MISSING = "area_missing"
    POLICY_CHANGED = "policy_changed"


@dataclass(frozen=True, slots=True)
class SelectionIssue:
    """One stale map reference detected before a prepared command is sent."""

    kind: SelectionIssueKind
    map_id: str = field(repr=False)
    selected_version: MapVersion | None = field(default=None, repr=False)
    current_version: MapVersion | None = field(default=None, repr=False)
    selected_user_map_version_id: str | None = field(default=None, repr=False)
    current_user_map_version_id: str | None = field(default=None, repr=False)
    area_type: AreaType | None = None
    area_id: str | None = field(default=None, repr=False)
    area_name: str | None = field(default=None, repr=False)
    selected_policy: AreaPolicy | None = None
    current_policy: AreaPolicy | None = None


class StaleSelectionError(ValueError):
    """A prepared selection refers to missing or changed map data."""

    issues: tuple[SelectionIssue, ...]

    def __init__(self, issues: tuple[SelectionIssue, ...]) -> None:
        self.issues = issues
        super().__init__("Selection refers to missing or changed map data")


@dataclass(frozen=True, slots=True)
class PreparedCleaning:
    """A resolved command with its exact wire snapshot and optional schedule."""

    robot: AccountRobot = field(repr=False)
    command: MissionCommand = field(repr=False)
    _payload: CommandPayload = field(repr=False, hash=False)
    smart_map: SmartMap | None = field(default=None, repr=False)
    areas: tuple[Room | Zone, ...] = ()
    ordered: bool = False
    preferences: CleaningPreferences | None = None
    schedule: ScheduledCommand | None = field(default=None, repr=False)

    def to_payload(self) -> CommandPayload:
        """Return a fresh request body for the selected transport."""
        return deepcopy(self._payload)

    def selection_issues(
        self, current_maps: Iterable[SmartMap]
    ) -> tuple[SelectionIssue, ...]:
        """Report changed map data for this prepared map-targeted command.

        Compare the selected map revision, area IDs and area policies with
        current visible maps for this robot. Whole-home selections return no
        issues. Missing report details are skipped where comparison is not
        detectable. This never redirects an area or substitutes a whole-home
        command.
        """
        selected = self.smart_map
        if selected is None:
            return ()
        maps = tuple(current_maps)
        map_id = selected.version.map_id
        current = matching_map(
            maps, robot_id=self.robot.robot_id, map_id=map_id
        )
        if current is None:
            if any(
                map.version.map_id == map_id
                and map.matches_robot(self.robot.robot_id)
                for map in maps
            ):
                raise ValueError(
                    "Conflicting current maps for the selected map"
                )
            return (SelectionIssue(SelectionIssueKind.MAP_MISSING, map_id),)
        issues: list[SelectionIssue] = []
        if (
            current.version != selected.version
            or current.user_map_version_id != selected.user_map_version_id
        ):
            issues.append(
                SelectionIssue(
                    SelectionIssueKind.REVISION_CHANGED,
                    map_id,
                    selected_version=selected.version,
                    current_version=current.version,
                    selected_user_map_version_id=selected.user_map_version_id,
                    current_user_map_version_id=current.user_map_version_id,
                )
            )
        for area in self.areas:
            if isinstance(area, Room):
                area_type = AreaType.ROOM
                selected_names = selected.rooms
                current_names = current.rooms
                selected_policies = selected.room_policies
                current_policies = current.room_policies
            else:
                area_type = AreaType.ZONE
                selected_names = selected.zones
                current_names = current.zones
                selected_policies = selected.zone_policies
                current_policies = current.zone_policies
            area_name = (
                None
                if selected_names is None
                else selected_names.get(area.area_id)
            )
            if current_names is not None and area.area_id not in current_names:
                issues.append(
                    SelectionIssue(
                        SelectionIssueKind.AREA_MISSING,
                        map_id,
                        area_type=area_type,
                        area_id=area.area_id,
                        area_name=area_name,
                    )
                )
                continue
            if selected_policies is None or current_policies is None:
                continue
            old_policy = selected_policies.get(area.area_id)
            new_policy = current_policies.get(area.area_id)
            if old_policy != new_policy:
                issues.append(
                    SelectionIssue(
                        SelectionIssueKind.POLICY_CHANGED,
                        map_id,
                        area_type=area_type,
                        area_id=area.area_id,
                        area_name=area_name,
                        selected_policy=old_policy,
                        current_policy=new_policy,
                    )
                )
        return tuple(issues)

    def with_favorite(self, favorite_id: str) -> Self:
        """Link a scheduled start to its matching saved favorite."""
        if self.command.favorite_id == favorite_id:
            return self
        return replace(
            self,
            command=replace(self.command, favorite_id=favorite_id),
            _payload={**self._payload, "favorite_id": favorite_id},
        )


def _area_from_target(smart_map: SmartMap, target: AreaTarget) -> Room | Zone:
    if target.kind is AreaType.ROOM:
        return Room(smart_map, target.area_id, preferences=target.preferences)
    if target.kind is AreaType.ZONE:
        return Zone(smart_map, target.area_id, preferences=target.preferences)
    raise ValueError("Expected a room or cleaning zone")


def prepare_cleaning(cleaning: Cleaning) -> PreparedCleaning:
    """Resolve one whole-home or targeted Cleaning to a command and areas."""
    return prepared_command(cleaning, cleaning_command(cleaning))


def prepared_command(
    cleaning: Cleaning, payload: CommandPayload
) -> PreparedCleaning:
    """Freeze the completed request after any favorite metadata is applied."""
    floor = cleaning.smart_map
    return PreparedCleaning(
        robot=cleaning.robot,
        command=read_command(payload, robot_id=cleaning.robot.robot_id),
        _payload=payload,
        smart_map=floor,
        areas=tuple(
            _area_from_target(floor, target) for target in cleaning.targets
        )
        if floor is not None
        else (),
        ordered=cleaning.ordered,
        preferences=cleaning.preferences,
    )


def prepare_room_cleaning(
    robot: AccountRobot,
    smart_map: SmartMap,
    rooms: Sequence[Room],
    *,
    ordered: bool,
) -> PreparedCleaning:
    """Resolve a legacy room-only selection using the active map revision."""
    payload = room_command(
        robot, smart_map, tuple(room.area_id for room in rooms), ordered
    )
    command = MissionCommand(
        name=CommandName.CLEAN,
        raw_name=CommandName.CLEAN.value,
        map_id=smart_map.version.map_id,
        map_version_id=smart_map.version.version_id,
        targets=tuple(
            AreaTarget(
                room.area_id, AreaType.ROOM, preferences=room.preferences
            )
            for room in rooms
        ),
        ordered=ordered,
    )
    return PreparedCleaning(
        robot=robot,
        _payload=payload,
        smart_map=smart_map,
        areas=tuple(rooms),
        ordered=ordered,
        command=command,
    )
