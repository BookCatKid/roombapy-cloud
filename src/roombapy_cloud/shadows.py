"""Reported values from Classic cloud shadows."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from enum import IntEnum, StrEnum
from math import ceil
from types import MappingProxyType
from typing import Literal, NotRequired, Required, Self, TypedDict, cast

from ._wire import numeric_flag
from .account import (
    AccountRobot,
    CapabilityFields,
    DigitalCapabilityFields,
    RobotCapabilities,
    read_capabilities,
)
from .commands import (
    CleaningFields,
    CommandPayload,
    MissionCommand,
    MissionInitiator,
    read_careful_drive,
    read_command,
    read_mission_initiator,
    read_obstacle_avoidance,
    read_suction_level,
)
from .docks import DockFields, DockHistory, DockStatus, read_dock
from .faults import FATAL_MISSION_ERRORS, MissionFault, mission_fault
from .favorites import Favorite
from .lights import ChargingLightPattern
from .maintenance import (
    MaintenanceThreshold,
    PartUnit,
    estimated_distance_feet,
)
from .maps import MapVersion, SmartMap
from .missions import Mission, MissionMatch, MissionReference
from .modes import (
    MissionCycle,
    MissionPhase,
    ObstacleAvoidance,
    OperatingMode,
    read_operating_mode,
)
from .pads import (
    PadCategory,
    PadWetness,
    PadWetnessFields,
    PassOverlap,
    read_wetness,
)
from .preferences import CleaningPasses, NavigationStrategy, VacuumPower
from .profiles import ProductProfile, SuctionLevel, product_profile_for_sku
from .readiness import CONDITIONAL_REASONS, ReadinessReason
from .schedules import (
    ScheduledStart,
    ScheduleEntry,
    ScheduleFields,
    read_entries,
    start_times,
)
from .sku import SkuType, classify_sku
from .teaming import (
    TeamingConfiguration,
    TeamingFields,
    TeamingState,
    read_teaming_state,
)
from .voices import RobotVoice, VoiceFields, read_voices


class MissionStatusFields(TypedDict, total=False):
    cycle: Required[str]
    phase: Required[str]
    error: Required[int]
    notReady: Required[int]
    condNotReady: list[int]
    nMssn: Required[int]
    missionId: str
    mssnM: int
    sqft: int
    expireM: int
    rechrgM: int
    mssnStrtTm: int
    expireTm: int
    rechrgTm: int
    initiator: str
    operatingMode: int


class _Bin(TypedDict, total=False):
    present: bool | int | float
    full: bool
    type: str


class PrecheckFields(TypedDict, total=False):
    readiness: int
    readinessTm: int


class SettingsFields[Switch](CleaningFields, total=False):
    precheck: PrecheckFields
    name: str
    mapUploadAllowed: Switch
    pmapLearningAllowed: Switch
    pmapCL: Switch
    wDevLoc: Switch
    bleDevLoc: Switch
    wTileScan: bool
    schedHold: Switch
    childLock: bool
    binTypeDetect: int
    chrgLrPtrn: int
    dispLight: int
    padWetness: PadWetnessFields
    navStrategy: int
    rankOverlap: int
    padDirtyPause: int
    padDryAllowed: int
    twoPass: Switch
    noAutoPasses: Switch
    binPause: Switch
    openOnly: Switch
    carpetBoost: Switch
    vacHigh: Switch


class OffsetEventFields(TypedDict):
    dt: int
    off: int


class _TimeZone(TypedDict):
    events: list[OffsetEventFields]


def _read_offset_events(
    report: _TimeZone,
) -> tuple[tuple[datetime, timezone], ...]:
    events = report["events"]
    if not events:
        raise ValueError("Expected a nonempty robot time offset array")
    result: list[tuple[datetime, timezone]] = []
    for event in events:
        epoch = event["dt"]
        minutes = event["off"]
        if type(epoch) is not int or type(minutes) is not int:
            raise TypeError("Expected integer robot time offset fields")
        if epoch < 0 or not -720 <= minutes <= 840:
            raise ValueError("Invalid robot time offset event")
        # Sapphire reserves zero timestamps after the first slot for padding.
        if epoch == 0 and result:
            break
        result.append(
            (
                datetime.fromtimestamp(epoch, UTC),
                timezone(timedelta(minutes=minutes)),
            )
        )
    return tuple(result)


class _Runtime(TypedDict, total=False):
    hr: int
    min: int
    sqft: int


class _BatteryInfo(TypedDict, total=False):
    mDate: str
    cCount: int


class _ResetCounters(TypedDict, total=False):
    nNavRst: int
    nMobRst: int
    nOomRst: int


class _SwitchCounters(TypedDict, total=False):
    nBumper: int
    nClean: int
    nSpot: int
    nDock: int
    nDrops: int


class RunCounters(_Runtime, total=False):
    nOpticalDD: int
    nPiezoDD: int
    nWStll: int
    nMBStll: int
    nCBump: int
    nOvertemps: int
    nScrubs: int
    nEvacs: int


class _NavigationReport(TypedDict):
    aMtrack: int
    nGoodLmrks: int


class _MissionNavigationReport(TypedDict):
    nMssn: int
    missionId: NotRequired[str]
    mTrk: int
    gLmk: int
    l_squal: int
    h_squal: int


class _MissionCounters(TypedDict, total=False):
    nMssn: int
    nMssnOk: int
    nMssnOK: int
    nMssnC: int
    nMssnF: int
    aMssnM: int
    aCycleM: int


class _ChargeCounters(TypedDict, total=False):
    nChgOk: int
    nChgErr: int
    nKnockoffs: int
    nChatters: int


class _DockingCounters(TypedDict, total=False):
    avgMin: int
    hOnDock: int
    nAvail: int


class _BoardRevisions(TypedDict, total=False):
    mobBrd: int
    NavBrd: int
    mobBlid: str
    navSerialNo: str
    wlan0HwAddr: str
    imuPartNo: str


class _ComponentVersions(TypedDict, total=False):
    mob: str
    mobBtl: str
    nav: str
    pwr: str
    sft: str
    bmp: str
    aoa: str
    cam: str
    linux: str
    con: str
    parcels: dict[str, str]


class MaintenanceFields(TypedDict):
    date: str
    runtime: int
    distance: int
    months: int
    notified: bool


class _MopReadiness(TypedDict):
    tankPresent: bool
    lidClosed: bool


class MapSharingFields(TypedDict, total=False):
    copy: list[int] | None
    share: list[int] | None


class _EnabledFeature(TypedDict):
    enabled: bool


class _OptionalFeatures(TypedDict, total=False):
    odoaLite: _EnabledFeature
    raas: _EnabledFeature


class _SmartHome(TypedDict, total=False):
    homeMonitoringAllowed: bool


class _ServiceEndpoints(TypedDict):
    svcDeplId: str


class _StreamingVideoStatus(TypedDict):
    channel: str


class ReportedFields(
    SettingsFields[bool | int | float],
    ScheduleFields,
    VoiceFields,
    total=False,
):
    optFeats: _OptionalFeatures
    smartHome: _SmartHome
    svcEndpoints: _ServiceEndpoints
    streamingVideoStatus: _StreamingVideoStatus
    teaming: TeamingFields
    regDate: str
    preventativeMaintenance: dict[str, MaintenanceFields]
    pmaps: list[dict[str, str]]
    pmapShare: MapSharingFields
    batteryType: str
    hardwareRev: int
    hwPartsRev: _BoardRevisions
    wifiSwVer: str
    runtimeStats: _Runtime
    batInfo: _BatteryInfo
    bbrstinfo: _ResetCounters
    bbswitch: _SwitchCounters
    bbrun: RunCounters
    bbmssn: _MissionCounters
    bbnav: _NavigationReport
    mssnNavStats: _MissionNavigationReport
    bbchg: _ChargeCounters
    bbchg3: _DockingCounters
    tz: _TimeZone
    timezone: str
    country: str
    imgUpload: int
    logUpload: bool | int | float
    noPP: bool | int | float
    tankLvl: int
    mopReady: _MopReadiness
    tankPresent: bool
    lidOpen: bool
    frAllowed: int
    detectedPad: str
    padWashAllowed: int
    connected: bool | int | float
    connectedv2: bool | int | float
    lastDisconnect: int
    batPct: int
    cleanMissionStatus: MissionStatusFields
    bin: _Bin
    dock: DockFields
    tileScan: bool | int | float
    ecoCharge: bool | int | float
    evacAllowed: bool | int | float
    sku: str
    soldAsSku: str
    cap: CapabilityFields
    digiCap: DigitalCapabilityFields | None
    softwareVer: str
    soundVer: int | str
    subModSwVer: _ComponentVersions
    deploymentState: int
    deploymentId: str
    lastSwUpdate: str
    lastCommand: CommandPayload | None


class ShadowState(TypedDict):
    reported: ReportedFields
    desired: NotRequired[Mapping[str, object]]


type _Signal = Literal["connected", "connectedv2", "batPct", "echo"]


class _UpdateTime(TypedDict):
    timestamp: int


class _Metadata(TypedDict, total=False):
    reported: dict[_Signal, _UpdateTime]


class ShadowSnapshot(TypedDict):
    metadata: NotRequired[_Metadata]
    timestamp: int
    state: ShadowState
    version: NotRequired[int]


class _Patch(TypedDict, total=False):
    desired: dict[str, object]
    reported: dict[str, object] | None


class ShadowUpdate(TypedDict):
    metadata: NotRequired[_Metadata]
    timestamp: int
    version: int
    state: _Patch


def _reported_metadata(
    document: ShadowSnapshot | ShadowUpdate,
) -> dict[_Signal, _UpdateTime]:
    metadata = document.get("metadata")
    return {} if metadata is None else metadata.get("reported", {})


def _updated_at(
    metadata: dict[_Signal, _UpdateTime], signal: _Signal
) -> datetime | None:
    if signal not in metadata:
        return None
    return datetime.fromtimestamp(metadata[signal]["timestamp"], UTC)


def _merge_fields(
    previous: Mapping[str, object], patch: Mapping[str, object]
) -> Mapping[str, object]:
    merged = dict(previous)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, dict):
            old = None if key == "lastCommand" else previous.get(key)
            merged[key] = _merge_fields(
                cast("Mapping[str, object]", old)
                if isinstance(old, dict)
                else {},
                cast("Mapping[str, object]", value),
            )
        else:
            merged[key] = value
    return merged


_SCHEDULE_KEYS: tuple[Literal["cleanSchedule", "cleanSchedule2"], ...] = (
    "cleanSchedule",
    "cleanSchedule2",
)


def apply_shadow_update(
    snapshot: ShadowSnapshot, update: ShadowUpdate, *, watch_schedule: bool
) -> ShadowSnapshot | None:
    """Keep requested starts separate from the robot's reported schedule."""
    state = update["state"]
    current = snapshot["state"].copy()
    if watch_schedule and "desired" in state:
        desired = state["desired"]
        if any(key in desired for key in _SCHEDULE_KEYS):
            current["desired"] = _merge_fields(
                current.get("desired", {}), desired
            )
    if "reported" not in state and current == snapshot["state"]:
        return None

    result: ShadowSnapshot = {
        **snapshot,
        "timestamp": update["timestamp"],
        "version": update["version"],
        "state": current,
    }
    if "reported" not in state:
        return result
    patch = state["reported"]
    if patch is None:
        _ = result.pop("metadata", None)
        reported: ReportedFields = {}
    else:
        reported = cast(
            "ReportedFields",
            _merge_fields(snapshot["state"]["reported"], patch),
        )
    current["reported"] = reported
    if patch is not None and ("metadata" in snapshot or "metadata" in update):
        metadata: dict[_Signal, _UpdateTime] = {
            key: value
            for key, value in _reported_metadata(snapshot).items()
            if key not in patch
        }
        metadata.update(_reported_metadata(update))
        result["metadata"] = {"reported": metadata}
    return result


@dataclass(frozen=True, slots=True)
class MissionStatus:
    """Mission readings at the shadow timestamp.

    cycle names the job and phase names its current activity. raw_cycle and
    raw_phase preserve exact spellings, including unrecognized values.
    mission_minutes is the robot's minute counter. elapsed_minutes uses
    the start clock when available. Identifiers and counters can persist
    after a run ends. Countdown values are rounded up to whole minutes.
    """

    cycle: MissionCycle
    phase: MissionPhase
    raw_cycle: str
    raw_phase: str
    error_code: int
    not_ready_code: int
    number: int
    mission_id: str | None
    mission_minutes: int | None
    initiator: MissionInitiator | None
    raw_initiator: str | None
    operating_mode: OperatingMode | None = None
    started_at: datetime | None = None
    expires_at: datetime | None = None
    recharge_ends_at: datetime | None = None
    elapsed_minutes: int | None = None
    minutes_until_expiry: int | None = None
    minutes_until_recharged: int | None = None
    conditional_not_ready_codes: tuple[int, ...] | None = None
    area_sqft: int | None = None

    def with_timers_at(self, instant: datetime) -> Self:
        """Recalculate elapsed and remaining minutes at an aware instant.

        Absolute timers advance locally. Minute counters without a clock
        retain their reported values until the next robot update.
        """
        if instant.utcoffset() is None:
            raise ValueError("Expected a timezone-aware instant")
        now = instant.astimezone(UTC).replace(microsecond=0)
        elapsed = self.elapsed_minutes
        if self.started_at is not None and self.cycle not in (
            MissionCycle.NONE,
            MissionCycle.DOCK,
        ):
            elapsed = max(0, (now - self.started_at) // timedelta(minutes=1))

        def remaining(
            deadline: datetime | None, minutes: int | None
        ) -> int | None:
            if deadline is None:
                return minutes
            return max(0, ceil((deadline - now).total_seconds() / 60))

        expiry = remaining(self.expires_at, self.minutes_until_expiry)
        recharge = remaining(
            self.recharge_ends_at, self.minutes_until_recharged
        )
        if (
            elapsed == self.elapsed_minutes
            and expiry == self.minutes_until_expiry
            and recharge == self.minutes_until_recharged
        ):
            return self
        return replace(
            self,
            elapsed_minutes=elapsed,
            minutes_until_expiry=expiry,
            minutes_until_recharged=recharge,
        )

    @property
    def known(self) -> bool:
        """Whether the reported cycle and phase are Classic mission values."""
        return (
            self.cycle is not MissionCycle.UNKNOWN
            and self.phase is not MissionPhase.UNKNOWN
        )

    @property
    def active(self) -> bool:
        """Whether a cycle other than NONE or a known busy phase is reported."""
        return self.cycle is not MissionCycle.NONE or self.phase not in (
            MissionPhase.STOPPED,
            MissionPhase.CHARGING,
            MissionPhase.UNKNOWN,
        )

    @property
    def cleaning(self) -> bool:
        """Whether the cycle is a cleaning mission type."""
        return self.cycle.cleaning

    @property
    def running(self) -> bool:
        """Whether the reported phase is run."""
        return self.phase is MissionPhase.RUNNING

    @property
    def paused(self) -> bool:
        """Whether a cleaning mission reported the stopped phase."""
        return self.cleaning and self.phase is MissionPhase.STOPPED

    @property
    def charging(self) -> bool:
        """Whether the reported phase is charging or recharging."""
        return self.phase in (
            MissionPhase.CHARGING,
            MissionPhase.MID_MISSION_CHARGING,
            MissionPhase.USER_CHARGE_COMMAND,
        )

    @property
    def returning(self) -> bool:
        """Whether the reported phase is returning to the dock."""
        return self.phase in (
            MissionPhase.POST_MISSION_DOCK_RETURN,
            MissionPhase.USER_DOCK_COMMAND,
        )

    @property
    def fault(self) -> MissionFault | None:
        """Active stuck or charging fault, excluding codes retained in other phases."""
        return mission_fault(self.phase, self.error_code)

    @property
    def error_is_fatal(self) -> bool:
        """Whether Classic flags this mission error as fatal."""
        return self.error_code in FATAL_MISSION_ERRORS

    @property
    def readiness(self) -> ReadinessReason:
        """Primary refusal reason, independent of mission errors and conditional checks."""
        code = self.not_ready_code
        return (
            ReadinessReason(code)
            if code in ReadinessReason
            else ReadinessReason.UNKNOWN
        )

    @property
    def ready_as_team_primary(self) -> bool:
        """Classic's primary mission check, independent of connectivity and pairing."""
        return (
            self.readiness is ReadinessReason.NONE
            and self.cycle is MissionCycle.NONE
        )

    @property
    def conditional_readiness(self) -> tuple[ReadinessReason, ...] | None:
        """Recognized reasons in report order, or None if the list was omitted.

        conditional_not_ready_codes retains every reported code.
        """
        if self.conditional_not_ready_codes is None:
            return None
        return tuple(
            CONDITIONAL_REASONS[code]
            for code in self.conditional_not_ready_codes
            if code in CONDITIONAL_REASONS
        )


def match_mission_history(
    status: MissionStatus,
    history: Iterable[Mission],
    *,
    robot_id: str,
) -> MissionMatch:
    """Match one robot's history window to an active or just-finished status.

    A mission ID takes precedence over the number and start time. When
    only the number is known, all matches on that robot remain candidates.
    """
    return MissionReference(
        robot_id, status.number, status.mission_id, status.started_at
    ).match_history(history)


@dataclass(frozen=True, slots=True)
class _Snapshot:
    timestamp: datetime
    robot_id: str | None = field(default=None, kw_only=True)


class BinType(StrEnum):
    """Bin type reported by the robot, independent of its detection setting."""

    STANDARD = "std"
    COMBO = "combo"


class StateSource(StrEnum):
    """How a state reached the caller, independent of the robot's connectivity."""

    SNAPSHOT = "snapshot"
    PATCH = "patch"
    GAP_REFRESH = "gap_refresh"
    RESUBSCRIBED = "resubscribed"


@dataclass(frozen=True, slots=True)
class MopReadiness:
    """Mop tank switches, independent of water level and robot lid state."""

    tank_present: bool
    lid_closed: bool


@dataclass(frozen=True, slots=True)
class CurrentState(_Snapshot):
    """One UTC timestamped snapshot. Unreported values are unknown.

    offset_events pairs each reported UTC transition with its new fixed offset.
    last_disconnect_code is the raw firmware diagnostic reason, not a named
    connection cause.
    """

    source: StateSource = field(
        default=StateSource.SNAPSHOT, kw_only=True, compare=False
    )
    battery_percent: int | None
    battery_updated_at: datetime | None = field(default=None, kw_only=True)
    mission: MissionStatus | None
    bin_present: bool | None
    bin_full: bool | None
    dock: DockStatus | None
    version: int | None = None
    detected_pad: PadCategory | str | None = None
    last_disconnect_code: int | None = None
    bin_type: BinType | str | None = None
    mop_readiness: MopReadiness | None = None
    tank_level: int | None = None
    tank_present: bool | None = None
    lid_open: bool | None = None
    service_deployment_id: str | None = None
    video_channel_suffix: str | None = None

    offset_events: tuple[tuple[datetime, timezone], ...] = ()

    map_copy_types: tuple[int, ...] | None = None
    map_share_types: tuple[int, ...] | None = None
    map_versions: Mapping[str, MapVersion] | None = None
    registration_date: date | None = None
    teaming: TeamingState | None = None

    def match_history(self, history: Iterable[Mission]) -> MissionMatch:
        """Match this snapshot's mission to reports from the same robot."""
        if self.mission is None or self.robot_id is None:
            return MissionMatch((), None)
        return match_mission_history(
            self.mission, history, robot_id=self.robot_id
        )

    @property
    def teaming_in_progress(self) -> bool | None:
        """Whether the team event was active at this shadow's timestamp."""
        if self.teaming is None:
            return None
        return self.teaming.in_progress_at(self.timestamp)

    def has_map_version(self, version: MapVersion) -> bool | None:
        """Whether the robot reports this exact revision, or None without a map list."""
        if self.map_versions is None:
            return None
        return self.map_versions.get(version.map_id) == version

    def supports_map_copy_type(self, source: SmartMap) -> bool | None:
        """Whether the robot lists this type for copying. Source eligibility is separate."""
        if self.map_copy_types is None or source.shareability_type is None:
            return None
        return source.shareability_type in self.map_copy_types

    def supports_map_share_type(self, source: SmartMap) -> bool | None:
        """Whether the robot lists this type for sharing, if both reports are available."""
        if self.map_share_types is None or source.shareability_type is None:
            return None
        return source.shareability_type in self.map_share_types

    def local_time_at(self, instant: datetime) -> datetime | None:
        """Use the reported offsets at an aware instant, or None before the first event.

        The final reported offset remains in effect until a new report arrives.
        """
        if instant.utcoffset() is None:
            raise ValueError("Expected a timezone-aware instant")
        zone = None
        for effective, offset in self.offset_events:
            if effective > instant:
                break
            zone = offset
        return None if zone is None else instant.astimezone(zone)

    @property
    def local_time(self) -> datetime | None:
        """The robot's local time at this snapshot, if reported."""
        return self.local_time_at(self.timestamp)

    @property
    def next_offset_event_at(self) -> datetime | None:
        """Next reported offset event in UTC, even if the offset stays the same."""
        return next(
            (dt for dt, _ in self.offset_events if dt > self.timestamp), None
        )

    @property
    def tank_low(self) -> bool | None:
        """Whether the robot reports 15 percent or less in its onboard tank."""
        return None if self.tank_level is None else self.tank_level <= 15

    @property
    def pad_dry_remaining(self) -> timedelta | None:
        """Estimated drying time left at this snapshot, if actively drying."""
        if self.dock is None or self.dock.pad_dry_ends_at is None:
            return None
        return self.dock.pad_dry_ends_at - self.timestamp

    @property
    def dock_known(self) -> bool | None:
        return None if self.dock is None else self.dock.known

    @property
    def dock_error_code(self) -> int | None:
        return None if self.dock is None else self.dock.error_code


def _mission_timer(value: int | None) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise TypeError("Expected an integer mission timer")
    # RobotMissionStatusEvent uses INT16_MIN for missing timer fields.
    return None if value == -32768 else value


def _read_mission_status(
    status: MissionStatusFields, timestamp: datetime, sku: str | None
) -> MissionStatus:
    source = status.get("initiator")
    raw_cycle = status["cycle"]
    raw_phase = status["phase"]
    cycle = MissionCycle.from_report(raw_cycle)
    phase = MissionPhase.from_report(raw_phase)
    conditions = _codes(status.get("condNotReady"))
    minutes = _mission_timer(status.get("mssnM"))
    start = _mission_timer(status.get("mssnStrtTm"))
    expiry = _mission_timer(status.get("expireTm"))
    recharge = _mission_timer(status.get("rechrgTm"))
    until_expiry = None
    until_recharged = None
    m6 = sku is not None and classify_sku(sku) is SkuType.SAN_MARINO
    if expiry is None:
        until_expiry = _mission_timer(status.get("expireM"))
        if (
            m6
            and until_expiry is not None
            and cycle is not MissionCycle.CLEAN
            and phase not in (MissionPhase.STUCK, MissionPhase.STOPPED)
        ):
            until_expiry = 0
    elif (
        expiry <= 0
        or not cycle.cleaning
        or phase not in (MissionPhase.STUCK, MissionPhase.STOPPED)
    ):
        expiry = None

    charging = phase in (
        MissionPhase.CHARGING,
        MissionPhase.MID_MISSION_CHARGING,
    )
    if recharge is None:
        until_recharged = _mission_timer(status.get("rechrgM"))
        if m6 and until_recharged is not None and not charging:
            until_recharged = 0
    elif recharge <= 0 or not charging:
        recharge = None

    return MissionStatus(
        cycle=cycle,
        phase=phase,
        raw_cycle=raw_cycle,
        raw_phase=raw_phase,
        error_code=status["error"],
        not_ready_code=status["notReady"],
        conditional_not_ready_codes=conditions,
        number=status["nMssn"],
        mission_id=status.get("missionId"),
        mission_minutes=minutes,
        area_sqft=status.get("sqft"),
        raw_initiator=source,
        initiator=None if source is None else read_mission_initiator(source),
        operating_mode=read_operating_mode(status.get("operatingMode")),
        started_at=datetime.fromtimestamp(start, UTC)
        if start is not None and start > 0
        else None,
        expires_at=datetime.fromtimestamp(expiry, UTC)
        if expiry is not None
        else None,
        recharge_ends_at=datetime.fromtimestamp(recharge, UTC)
        if recharge is not None
        else None,
        elapsed_minutes=minutes if start is None else 0,
        minutes_until_expiry=until_expiry,
        minutes_until_recharged=until_recharged,
    ).with_timers_at(timestamp)


def _calendar_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def _reported_map_versions(
    rows: list[dict[str, str]],
) -> Mapping[str, MapVersion]:
    versions: dict[str, MapVersion] = {}
    for row in rows:
        if len(row) > 1:
            raise ValueError("Expected at most one map ID per version record")
        for map_id, version_id in row.items():
            # AssetCurrentPMapVersionsDeserializer assigns entries in report order.
            versions[map_id] = MapVersion(map_id, version_id)
    return MappingProxyType(versions)


def _codes(values: list[int] | None) -> tuple[int, ...] | None:
    if values is None:
        return None
    if any(type(value) is not int for value in values):
        raise TypeError("Expected integer codes")
    return tuple(values)


def parse_current_state(
    snapshot: ShadowSnapshot,
    *,
    robot_id: str | None = None,
    sku: str | None = None,
    source: StateSource = StateSource.SNAPSHOT,
) -> CurrentState:
    """Read a shadow at its timestamp. Supply the SKU for legacy m6 timer rules
    when it is absent from the report.
    """
    reported = snapshot["state"]["reported"]
    tank_level = reported.get("tankLvl")
    if tank_level is not None:
        if type(tank_level) is not int:
            raise TypeError("Expected an integer robot tank level")
        if not 0 <= tank_level <= 100:
            raise ValueError("Robot tank level must be between 0 and 100")
    if "tankPresent" in reported and type(reported["tankPresent"]) is not bool:
        raise TypeError("Expected a boolean tank presence flag")
    if "lidOpen" in reported and type(reported["lidOpen"]) is not bool:
        raise TypeError("Expected a boolean lid state")
    disconnect = reported.get("lastDisconnect")
    if disconnect is not None and type(disconnect) is not int:
        raise TypeError("Expected an integer disconnect reason")
    timestamp = datetime.fromtimestamp(snapshot["timestamp"], UTC)
    status = reported.get("cleanMissionStatus")
    mission = (
        None
        if status is None
        else _read_mission_status(
            status,
            timestamp,
            sku if sku is not None else reported.get("sku"),
        )
    )
    bin_state = reported.get("bin", {})
    bin_present = numeric_flag(bin_state.get("present"))
    bin_type = bin_state.get("type")
    if bin_type is not None and bin_type in BinType:
        bin_type = BinType(bin_type)
    if "full" in bin_state and type(bin_state["full"]) is not bool:
        raise TypeError("Expected a boolean bin full flag")
    dock = reported.get("dock")
    sharing = reported.get("pmapShare", {})
    return CurrentState(
        source=source,
        service_deployment_id=reported["svcEndpoints"]["svcDeplId"]
        if "svcEndpoints" in reported
        else None,
        video_channel_suffix=reported["streamingVideoStatus"]["channel"]
        if "streamingVideoStatus" in reported
        else None,
        teaming=read_teaming_state(reported.get("teaming")),
        registration_date=_calendar_date(reported["regDate"])
        if "regDate" in reported
        else None,
        map_versions=_reported_map_versions(reported["pmaps"])
        if "pmaps" in reported
        else None,
        map_copy_types=_codes(sharing.get("copy")),
        map_share_types=_codes(sharing.get("share")),
        robot_id=robot_id,
        timestamp=timestamp,
        version=snapshot.get("version"),
        battery_percent=reported.get("batPct"),
        battery_updated_at=_updated_at(_reported_metadata(snapshot), "batPct"),
        offset_events=_read_offset_events(reported["tz"])
        if "tz" in reported
        else (),
        mop_readiness=MopReadiness(
            tank_present=reported["mopReady"]["tankPresent"],
            lid_closed=reported["mopReady"]["lidClosed"],
        )
        if "mopReady" in reported
        else None,
        tank_level=tank_level,
        tank_present=reported.get("tankPresent"),
        lid_open=reported.get("lidOpen"),
        last_disconnect_code=disconnect,
        detected_pad=PadCategory.from_report(reported.get("detectedPad")),
        mission=mission,
        bin_present=bin_present,
        bin_full=bin_state.get("full"),
        bin_type=bin_type,
        dock=None
        if dock is None
        else read_dock(
            dock, bin_present=bin_present, timestamp=snapshot["timestamp"]
        ),
    )


class BinDetection(IntEnum):
    """Combo bin configuration, independent of the physical bin presence report."""

    NO_COMBO_BIN = 0
    COMBO_BIN_MANUAL = 1
    COMBO_BIN_AUTOMATIC = 2


@dataclass(frozen=True, slots=True)
class RobotSettings(_Snapshot):
    """Reported preferences. Missing switches have no inferred default.

    country_code belongs to the robot.
    """

    eco_charge: bool | None
    schedule_on_hold: bool | None
    two_pass: bool | None
    automatic_passes_disabled: bool | None
    pause_on_full_bin: bool | None
    evacuation_allowed: bool | None
    child_lock: bool | None
    disposable_pad_wetness: PadWetness | int | None = None
    reusable_pad_wetness: PadWetness | int | None = None
    pad_plate_wetness: PadWetness | int | None = None
    pause_on_dirty_pad: bool | None = None
    pad_drying_allowed: bool | None = None
    pad_washing_allowed: bool | None = None
    edge_cleaning: bool | None = None
    careful_drive: bool | None = None
    obstacle_avoidance: ObstacleAvoidance | int | None = None
    vacuum_power: VacuumPower | None = None
    charging_light_pattern: ChargingLightPattern | None = None
    suction_level: SuctionLevel | int | None = None
    map_upload_allowed: bool | None = None
    map_learning_allowed: bool | None = None
    continuous_learning_allowed: bool | None = None
    wifi_device_localization_allowed: bool | None = None
    ble_device_localization_allowed: bool | None = None
    tile_scan_allowed: bool | None = None
    readiness_precheck_enabled: bool | None = None
    readiness_precheck_lead_time: timedelta | None = None
    version: int | None = None
    bin_detection: BinDetection | int | None = None
    refill_allowed: bool | None = None
    navigation_strategy: NavigationStrategy | None = None
    pass_overlap: PassOverlap | int | None = None
    name: str | None = None
    timezone_name: str | None = None
    country_code: str | None = None
    log_upload_allowed: bool | None = None
    persistent_passes_disabled: bool | None = None
    voice: RobotVoice | None = None
    available_voices: tuple[RobotVoice, ...] | None = None

    def pad_wetness_options(
        self, robot: AccountRobot
    ) -> tuple[PadWetness, ...] | None:
        """Return writable levels, an empty tuple if unsupported, or None if unknown."""
        if self.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        if self.pad_plate_wetness is not None and (
            self.reusable_pad_wetness is not None
            or self.disposable_pad_wetness is not None
        ):
            raise ValueError("Conflicting pad wetness layouts")
        if robot.sku_type is SkuType.CONGO_VACUUM:
            return ()
        if robot.sku_type is SkuType.CONGO_COMBO:
            supported = robot.capabilities.supports_pad_plate_wetness
            if supported is False:
                return ()
            profile = robot.product_profile
            if (
                supported is None
                or profile is None
                or self.pad_plate_wetness is None
            ):
                return None
            return profile.pad_plate_wetness_levels
        if self.pad_plate_wetness is not None:
            # Atlantis uses the ordinary pad wetness event for the plate.
            return (
                tuple(PadWetness) if robot.sku_type is SkuType.ATLANTIS else ()
            )
        return (
            tuple(PadWetness)
            if self.reusable_pad_wetness is not None
            else None
        )

    @property
    def passes(self) -> CleaningPasses | None:
        if self.automatic_passes_disabled is False:
            return CleaningPasses.AUTO
        return CleaningPasses.explicit(
            self.two_pass, self.automatic_passes_disabled
        )


def _binary_setting(value: int | None) -> bool | None:
    if value is None:
        return None
    if type(value) is not int or value not in (0, 1):
        raise ValueError("Expected a 0 or 1 setting")
    return value == 1


def reported_schedule_hold(snapshot: ShadowSnapshot) -> bool | None:
    return numeric_flag(snapshot["state"]["reported"].get("schedHold"))


def parse_settings(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotSettings:
    """Read reported settings from a named or unnamed shadow."""
    reported = snapshot["state"]["reported"]
    if "childLock" in reported and type(reported["childLock"]) is not bool:
        raise TypeError("Expected a boolean child lock setting")
    if "chrgLrPtrn" in reported and type(reported["chrgLrPtrn"]) is not int:
        raise TypeError("Expected an integer charging light pattern")
    detection = reported.get("binTypeDetect")
    if "binTypeDetect" in reported:
        if type(detection) is not int:
            raise TypeError("Expected an integer bin detection setting")
        if detection in BinDetection:
            detection = BinDetection(detection)
    pattern = reported.get("chrgLrPtrn")
    charging_pattern = (
        ChargingLightPattern(pattern)
        if pattern is not None and pattern in ChargingLightPattern
        else None
    )
    boost = numeric_flag(reported.get("carpetBoost"))
    high = numeric_flag(reported.get("vacHigh"))
    power = None
    if high is True:
        power = VacuumPower.HIGH
    elif high is False and boost is not None:
        power = VacuumPower.NORMAL if boost else VacuumPower.LOW
    open_only = numeric_flag(reported.get("openOnly"))
    precheck: PrecheckFields = reported.get("precheck", {})
    for key, value in precheck.items():
        if key in ("readiness", "readinessTm") and type(value) is not int:
            raise TypeError("Expected an integer readiness precheck setting")
    if "country" in reported and len(reported["country"].encode()) != 2:
        raise ValueError("Expected a two-byte robot country code")
    voice, available_voices = read_voices(reported)
    strategy = None
    if "navStrategy" in reported:
        strategy = (
            NavigationStrategy.RANDOM
            if reported["navStrategy"] == 0
            else NavigationStrategy.SYSTEMATIC
        )
    return RobotSettings(
        navigation_strategy=strategy,
        readiness_precheck_enabled=precheck["readiness"] != 0
        if "readiness" in precheck
        else None,
        readiness_precheck_lead_time=timedelta(seconds=precheck["readinessTm"])
        if "readinessTm" in precheck
        else None,
        voice=voice,
        available_voices=available_voices,
        name=reported.get("name"),
        timezone_name=reported.get("timezone"),
        country_code=reported.get("country"),
        log_upload_allowed=numeric_flag(reported.get("logUpload")),
        persistent_passes_disabled=numeric_flag(reported.get("noPP")),
        version=snapshot.get("version"),
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        careful_drive=read_careful_drive(reported),
        obstacle_avoidance=read_obstacle_avoidance(reported),
        edge_cleaning=None if open_only is None else not open_only,
        vacuum_power=power,
        eco_charge=numeric_flag(reported.get("ecoCharge")),
        schedule_on_hold=reported_schedule_hold(snapshot),
        two_pass=numeric_flag(reported.get("twoPass")),
        automatic_passes_disabled=numeric_flag(reported.get("noAutoPasses")),
        pause_on_full_bin=numeric_flag(reported.get("binPause")),
        evacuation_allowed=numeric_flag(reported.get("evacAllowed")),
        child_lock=reported.get("childLock"),
        bin_detection=detection,
        pass_overlap=PassOverlap.percentage(
            min(100, max(0, reported["rankOverlap"]))
        )
        if "rankOverlap" in reported
        else None,
        charging_light_pattern=charging_pattern,
        suction_level=read_suction_level(reported),
        map_upload_allowed=numeric_flag(reported.get("mapUploadAllowed")),
        map_learning_allowed=numeric_flag(reported.get("pmapLearningAllowed")),
        continuous_learning_allowed=numeric_flag(reported.get("pmapCL")),
        wifi_device_localization_allowed=numeric_flag(reported.get("wDevLoc")),
        ble_device_localization_allowed=numeric_flag(
            reported.get("bleDevLoc")
        ),
        tile_scan_allowed=numeric_flag(reported.get("tileScan")),
        pause_on_dirty_pad=_binary_setting(reported.get("padDirtyPause")),
        pad_drying_allowed=_binary_setting(reported.get("padDryAllowed")),
        refill_allowed=_binary_setting(reported.get("frAllowed")),
        pad_washing_allowed=_binary_setting(reported.get("padWashAllowed")),
        **read_wetness(reported.get("padWetness", {})),
    )


@dataclass(frozen=True, slots=True)
class RobotConnectivity(_Snapshot):
    """Last reported cloud connection and independent presence signal.

    Neither establishes current reachability. The timestamp belongs to the
    shadow document and may reflect an unrelated update.
    """

    connected: bool | None
    present: bool | None
    version: int | None = None
    connection_updated_at: datetime | None = None
    presence_updated_at: datetime | None = None
    echo_updated_at: datetime | None = None

    @property
    def last_signal_at(self) -> datetime | None:
        """Latest timestamp of a connection, presence or echo observation.

        Includes offline signals. None means no signal has a field timestamp.
        A later update to an unrelated field does not advance this time.
        """
        times = (
            self.connection_updated_at,
            self.presence_updated_at,
            self.echo_updated_at,
        )
        return max(
            (stamp for stamp in times if stamp is not None), default=None
        )


def parse_connectivity(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotConnectivity:
    """Read connection and presence reports, leaving absent signals unknown."""
    reported = snapshot["state"]["reported"]
    metadata = _reported_metadata(snapshot)
    return RobotConnectivity(
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        version=snapshot.get("version"),
        connected=numeric_flag(reported.get("connected")),
        present=numeric_flag(reported.get("connectedv2")),
        connection_updated_at=_updated_at(metadata, "connected"),
        presence_updated_at=_updated_at(metadata, "connectedv2"),
        echo_updated_at=_updated_at(metadata, "echo"),
    )


class BatteryType(StrEnum):
    """Battery codes recognized by the Classic app."""

    NONE = "none"
    NIMH = "nimh"
    LITHIUM = "lith"
    LITHIUM_2600 = "li26"
    F12432832P = "f12432832p"
    F12432832R = "f12432832r"
    F12432712 = "f12432712"
    F12432784 = "f12432784"
    F12433011 = "f12433011"
    BUMBLE = "bumble"
    BST_BUMBLE_R = "bstbumbler"


@dataclass(frozen=True, slots=True)
class RobotServices(_Snapshot):
    """Optional service flags from the robot.

    home_monitoring_allowed reports service permission for Remote Check In.
    True alone does not establish camera activation or stream availability.
    None means the robot did not report permission.
    """

    obstacle_avoidance_lite_enabled: bool | None
    subscription_enabled: bool | None
    home_monitoring_allowed: bool | None
    version: int | None


def parse_services(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotServices:
    """Read Classic optional features from ro-services or the shared shadow."""
    reported = snapshot["state"]["reported"]
    features = reported.get("optFeats")
    return RobotServices(
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        robot_id=robot_id,
        version=snapshot.get("version"),
        home_monitoring_allowed=reported["smartHome"].get(
            "homeMonitoringAllowed"
        )
        if "smartHome" in reported
        else None,
        obstacle_avoidance_lite_enabled=features["odoaLite"]["enabled"]
        if features is not None and "odoaLite" in features
        else None,
        subscription_enabled=features["raas"]["enabled"]
        if features is not None and "raas" in features
        else None,
    )


@dataclass(frozen=True, slots=True)
class RobotHardware(_Snapshot):
    """Reported hardware revisions and battery pack observations.

    battery_manufactured_on and battery_charge_cycles describe the installed
    pack. A replacement can change both. Neither is a robot lifetime total.
    Missing observations are None.
    """

    battery_type: BatteryType | str | None
    hardware_revision: int | None
    mobility_board_revision: int | None
    navigation_board_revision: int | None
    wifi_software_version: str | None
    shadow_version: int | None
    mobility_board_id: str | None = field(repr=False)
    navigation_serial_number: str | None = field(repr=False)
    wifi_mac_address: str | None = field(repr=False)
    imu_part_number: str | None
    battery_manufactured_on: date | None
    battery_charge_cycles: int | None


def parse_hardware(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotHardware:
    """Read ro-configinfo or a shared shadow."""
    reported = snapshot["state"]["reported"]
    battery = reported.get("batteryType")
    if battery is not None:
        code = battery.lower()
        if code in BatteryType:
            battery = BatteryType(code)
    pack: _BatteryInfo = reported.get("batInfo", {})
    boards: _BoardRevisions = reported.get("hwPartsRev", {})
    hardware = reported.get("hardwareRev")
    mobility = boards.get("mobBrd")
    navigation = boards.get("NavBrd")
    for revision in (hardware, mobility, navigation):
        if revision is not None and type(revision) is not int:
            raise TypeError("Expected an integer hardware revision")
    return RobotHardware(
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        shadow_version=snapshot.get("version"),
        battery_type=battery,
        battery_manufactured_on=_calendar_date(pack["mDate"])
        if "mDate" in pack
        else None,
        battery_charge_cycles=pack.get("cCount"),
        hardware_revision=hardware,
        mobility_board_revision=mobility,
        navigation_board_revision=navigation,
        wifi_software_version=reported.get("wifiSwVer"),
        mobility_board_id=boards.get("mobBlid"),
        navigation_serial_number=boards.get("navSerialNo"),
        wifi_mac_address=boards.get("wlan0HwAddr"),
        imu_part_number=boards.get("imuPartNo"),
    )


@dataclass(frozen=True, slots=True)
class RobotIdentity(_Snapshot):
    """The robot's reported SKU, Classic category and capabilities."""

    sku: str | None
    sku_type: SkuType | None
    capabilities: RobotCapabilities
    sold_as_sku: str | None
    shadow_version: int | None

    @property
    def product_sku(self) -> str | None:
        """Classic uses a nonempty sold-as SKU for product information."""
        return self.sold_as_sku or self.sku

    @property
    def product_profile(self) -> ProductProfile | None:
        sku = self.product_sku
        return None if sku is None else product_profile_for_sku(sku)


def parse_identity(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotIdentity:
    """Read the SKU from the unnamed shadow."""
    reported = snapshot["state"]["reported"]
    sku = reported.get("sku")
    category = None if sku is None else classify_sku(sku)
    sold_as_sku = reported.get("soldAsSku")
    return RobotIdentity(
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        sku=sku,
        sku_type=category,
        sold_as_sku=sold_as_sku,
        shadow_version=snapshot.get("version"),
        capabilities=read_capabilities(
            reported.get("cap"),
            reported.get("digiCap"),
            sku,
            reported.get("softwareVer"),
            category=category if sku else None,
            sold_as_sku=sold_as_sku,
        ),
    )


@dataclass(frozen=True, slots=True)
class ComponentVersions:
    """Installed component versions. Empty strings are preserved when reported."""

    mobility: str | None
    mobility_bootloader: str | None
    navigation: str | None
    power: str | None
    safety: str | None
    bumper: str | None
    aoa: str | None
    camera: str | None
    linux: str | None
    connectivity: str | None
    parcels: Mapping[str, str] | None = field(hash=False)


def _component_versions(row: _ComponentVersions) -> ComponentVersions:
    parcels = row.get("parcels")
    return ComponentVersions(
        mobility=row.get("mob"),
        mobility_bootloader=row.get("mobBtl"),
        navigation=row.get("nav"),
        power=row.get("pwr"),
        safety=row.get("sft"),
        bumper=row.get("bmp"),
        aoa=row.get("aoa"),
        camera=row.get("cam"),
        linux=row.get("linux"),
        connectivity=row.get("con"),
        parcels=None if parcels is None else MappingProxyType(parcels.copy()),
    )


class FirmwareUpdateOrigin(StrEnum):
    """Reported deployment origin, independent of installation status."""

    ON_DEMAND = "on_demand"
    LANGUAGE_PACK = "language_pack"
    OTHER = "other"


class FirmwareUpdateStatus(StrEnum):
    """Classic update state. Idle alone does not confirm a successful install."""

    IDLE = "idle"
    DOWNLOAD_AVAILABLE = "download_available"
    READY_TO_INSTALL = "ready_to_install"
    DOWNLOADING = "downloading"
    INSTALLING = "installing"
    ERROR = "error"

    @property
    def terminal(self) -> bool:
        return self in (FirmwareUpdateStatus.IDLE, FirmwareUpdateStatus.ERROR)


# The shadow codes for ready and downloading differ from Android's enum ordinals.
_UPDATE_STATES = {
    0: FirmwareUpdateStatus.IDLE,
    1: FirmwareUpdateStatus.DOWNLOAD_AVAILABLE,
    2: FirmwareUpdateStatus.READY_TO_INSTALL,
    3: FirmwareUpdateStatus.DOWNLOADING,
    4: FirmwareUpdateStatus.INSTALLING,
}


@dataclass(frozen=True, slots=True)
class RobotSoftware(_Snapshot):
    """Installed software and the last command reported in the software shadow.

    audio_version identifies the audio pack used for language selection.
    last_updated_at is when the robot reports its last software update
    was installed, in UTC. It is None if the robot omits the date.
    """

    version: str | None
    last_command: MissionCommand | None = None
    last_updated_at: datetime | None = None
    shadow_version: int | None = None
    components: ComponentVersions | None = None
    audio_version: int | None = None
    update_status: FirmwareUpdateStatus | None = None
    update_error_code: int | None = None
    update_id: str | None = None

    @property
    def update_origin(self) -> FirmwareUpdateOrigin | None:
        """Classify the deployment identifier when one was reported."""
        if self.update_id is None:
            return None
        if self.update_id.startswith("LANG"):
            return FirmwareUpdateOrigin.LANGUAGE_PACK
        if self.update_id.startswith("USER"):
            return FirmwareUpdateOrigin.ON_DEMAND
        return FirmwareUpdateOrigin.OTHER

    @property
    def update_user_initiated(self) -> bool | None:
        """Classic counts both on-demand paths as user initiated."""
        origin = self.update_origin
        return (
            None
            if origin is None
            else origin is not FirmwareUpdateOrigin.OTHER
        )


def parse_software(
    snapshot: ShadowSnapshot, *, robot_id: str | None = None
) -> RobotSoftware:
    """Read the installed version independently of pending software requests."""
    raw = snapshot["state"]["reported"].get("lastCommand")
    return software_report(snapshot, robot_id, reported_command(raw))


def reported_command(
    raw: CommandPayload | None,
    *,
    robot_id: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> MissionCommand | None:
    if raw is None or raw == {}:
        return None
    return read_command(raw, robot_id=robot_id, smart_maps=smart_maps)


def software_report(
    snapshot: ShadowSnapshot,
    robot_id: str | None,
    command: MissionCommand | None,
) -> RobotSoftware:
    reported = snapshot["state"]["reported"]
    update_id = reported.get("deploymentId")
    code = reported.get("deploymentState")
    status = None
    if code is not None:
        if type(code) is not int:
            raise TypeError("Expected an integer software update state")
        status = _UPDATE_STATES.get(code, FirmwareUpdateStatus.ERROR)
    updated_at = None
    if "lastSwUpdate" in reported:
        stamp = reported["lastSwUpdate"]
        updated_at = datetime.strptime(
            stamp.removesuffix("+0000"), "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=UTC)
    audio_version = None
    if "soundVer" in reported:
        # Classic stores the numeric or decimal-string version as a signed short.
        value = (int(reported["soundVer"]) + 32768) % 65536 - 32768
        if value != -32768:
            audio_version = value
    return RobotSoftware(
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        version=reported.get("softwareVer"),
        audio_version=audio_version,
        components=_component_versions(reported["subModSwVer"])
        if "subModSwVer" in reported
        else None,
        last_updated_at=updated_at,
        update_id=update_id,
        update_status=status,
        update_error_code=code
        if status is FirmwareUpdateStatus.ERROR
        else None,
        shadow_version=snapshot.get("version"),
        last_command=command,
    )


def schedule_change_pending(snapshot: ShadowSnapshot) -> bool:
    """Whether a schedule write is still waiting for a matching report."""
    state = snapshot["state"]
    if "desired" not in state:
        return False
    desired = state["desired"]
    reported = state["reported"]
    return any(
        key in desired and desired[key] != reported.get(key)
        for key in _SCHEDULE_KEYS
    )


@dataclass(frozen=True, slots=True)
class RobotSchedule(_Snapshot):
    """Reported entries and the robot-wide hold, when available.

    The version and timestamp belong to the schedule. Robots with separate
    settings can report the hold at a different time.
    """

    entries: tuple[ScheduleEntry, ...] | None
    version: int | None
    change_pending: bool
    on_hold: bool | None = None

    @property
    def needs_area_names(self) -> bool:
        """Whether this robot's maps can name a scheduled target."""
        return any(entry.needs_area_names for entry in self.entries or ())

    def with_area_names(self, smart_maps: Iterable[SmartMap]) -> Self:
        """Name reported targets without changing the schedule version."""
        if not self.entries:
            return self
        maps = tuple(smart_maps)
        return replace(
            self,
            entries=tuple(
                entry.with_area_names(maps) for entry in self.entries
            ),
        )

    def version_for_update(self, robot: AccountRobot) -> int:
        """Return the version required for a conditional replacement."""
        if self.robot_id != robot.robot_id:
            raise ValueError("Schedule belongs to another robot")
        if self.change_pending:
            raise ValueError("Schedule change pending")
        if self.version is None:
            raise ValueError("Expected a schedule version")
        return self.version

    def active_entries(
        self, settings: RobotSettings | None = None
    ) -> tuple[ScheduleEntry, ...] | None:
        """Return enabled entries after applying the robot-wide schedule hold.

        Supplied settings replace the snapshot's hold. None means missing
        reports prevent a decision.
        """
        hold = self.on_hold
        if settings is not None:
            if settings.robot_id != self.robot_id:
                raise ValueError(
                    "Settings and schedule belong to different robots"
                )
            hold = settings.schedule_on_hold
        if hold is True:
            return ()
        if self.entries is None:
            return None
        enabled = tuple(entry for entry in self.entries if entry.enabled)
        if enabled and hold is None:
            return None
        return enabled

    def upcoming_cleanings(
        self,
        state: CurrentState,
        settings: RobotSettings | None = None,
        *,
        after: datetime,
        until: datetime | None = None,
    ) -> tuple[ScheduledStart, ...] | None:
        """Project active starts strictly after an aware instant.

        Without until, return one start per entry. Otherwise include all
        weekly matches before until and only the next one-time candidate.
        A repeated wall time can match two distinct instants.

        Times use the robot's reported offsets. An empty tuple means no
        matching starts. None means the available reports are insufficient.
        This projection cannot guarantee the robot will be ready to run.
        """
        if state.robot_id != self.robot_id:
            raise ValueError("Clock and schedule belong to different robots")
        return projected_cleanings(
            self.active_entries(settings), state, after, until
        )

    def entries_for_team(
        self, team: TeamingConfiguration
    ) -> tuple[ScheduleEntry, ...] | None:
        """Find every primary schedule entry linked to this secondary action."""
        if self.robot_id != team.primary_robot_id:
            raise ValueError("Expected the primary robot's schedule")
        if self.entries is None:
            return None
        return tuple(
            entry for entry in self.entries if team.linked_from(entry)
        )

    def entries_for_favorite(
        self, favorite: Favorite
    ) -> tuple[ScheduleEntry, ...] | None:
        """Return linked entries in schedule order, or None for an unreported schedule."""
        if self.entries is None:
            return None
        return tuple(
            entry
            for entry in self.entries
            if entry.command.favorite_id == favorite.favorite_id
        )


def projected_cleanings(
    active: tuple[ScheduleEntry, ...] | None,
    state: CurrentState | None,
    after: datetime,
    until: datetime | None,
) -> tuple[ScheduledStart, ...] | None:
    """Project a robot's enabled entries using its clock, if needed."""
    if after.utcoffset() is None or (
        until is not None and until.utcoffset() is None
    ):
        raise ValueError("Expected a timezone-aware instant")
    if active is None:
        return None
    if not active:
        return ()
    after = after.astimezone(UTC)
    if state is None or state.local_time_at(after) is None:
        return None
    starts = [
        ScheduledStart(instant, entry)
        for entry in active
        for instant in start_times(entry, after, until, state.offset_events)
    ]
    starts.sort(key=lambda start: start.starts_at)
    return tuple(starts)


def parse_schedule(
    snapshot: ShadowSnapshot,
    *,
    robot_id: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> RobotSchedule:
    """Read a single daily or multi-entry schedule from a complete snapshot."""
    return RobotSchedule(
        version=snapshot.get("version"),
        change_pending=schedule_change_pending(snapshot),
        on_hold=reported_schedule_hold(snapshot),
        robot_id=robot_id,
        timestamp=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        entries=read_entries(
            snapshot["state"]["reported"],
            robot_id=robot_id,
            smart_maps=smart_maps,
        ),
    )


@dataclass(frozen=True, slots=True)
class MaintenanceRecord:
    """Legacy part counters recorded at service.

    Usage since service is unknown for missing or rolled-back totals.
    Distance since service is estimated from the lifetime cleaning area.
    """

    recorded_on: date
    runtime_minutes: int
    distance_feet: int
    months: int
    notified: bool
    minutes_since_service: int | None
    estimated_feet_since_service: float | None = None


@dataclass(frozen=True, slots=True)
class NavigationReadings:
    """Optical floor tracking percentage and good visual landmark count.

    These are mission report readings, not lifetime totals. The unnumbered
    report can differ from the one carrying a mission number.
    """

    tracking_percent: int
    good_landmarks: int


@dataclass(frozen=True, slots=True)
class MissionNavigation(NavigationReadings):
    """Surface quality percentages describe optical sensor samples.

    Sapphire counts samples below 40 as low and above 100 as high. These
    readings do not measure the probability of a correct map location.
    """

    mission_number: int
    mission_id: str | None
    low_surface_quality_percent: int
    high_surface_quality_percent: int


@dataclass(frozen=True, slots=True)
class RobotLifetime:
    """Robot counters independent of retained history. Missing totals are unknown.

    Runtime and area can come from a different snapshot than the other counters.
    Outcome counts need not sum to cleaning_jobs. Averages come from the robot.
    Docked hours include time spent on the dock after charging completes.
    average_cycle_minutes and average_minutes_per_job are separate counters.
    Optical and piezo readings can overlap. Never sum them into dirt_events.
    Navigation boots, mobility resets and out-of-memory events are independent
    observations. They do not attribute a failure to a mission.
    """

    robot_id: str | None
    runtime_snapshot_at: datetime
    statistics_snapshot_at: datetime
    runtime_minutes: int | None
    area_sqft: int | None
    cleaning_jobs: int | None
    average_minutes_per_job: int | None
    dirt_events: int | None
    robot_evacuations: int | None
    completed_jobs: int | None = None
    cancelled_jobs: int | None = None
    failed_jobs: int | None = None
    completed_charges: int | None = None
    average_charge_minutes: int | None = None
    dockings: int | None = None
    docked_hours: int | None = None
    dock_knockoffs: int | None = None
    dock_contact_chatter_events: int | None = None
    optical_dirt_events: int | None = None
    piezo_dirt_events: int | None = None
    drive_stalls: int | None = None
    main_brush_stalls: int | None = None
    constant_bump_events: int | None = None
    thermal_protection_events: int | None = None
    average_cycle_minutes: int | None = None
    charging_errors: int | None = None
    navigation: NavigationReadings | None = None
    mission_navigation: MissionNavigation | None = None
    navigation_boots: int | None = None
    mobility_resets: int | None = None
    out_of_memory_events: int | None = None
    bumper_presses: int | None = None
    clean_button_presses: int | None = None
    spot_button_presses: int | None = None
    dock_button_presses: int | None = None
    wheel_drops: int | None = None
    maintenance: Mapping[str, MaintenanceRecord] | None = None
    dock_history: DockHistory | None = None

    def with_dock_history(self, history: DockHistory) -> Self:
        """Combine this snapshot with the same robot's dock history offline."""
        if self.robot_id is None or history.robot_id != self.robot_id:
            raise ValueError("Dock history must belong to the selected robot")
        return replace(self, dock_history=history)

    @property
    def evacuations(self) -> int | None:
        """Robot counter, or the sum of dock lifetime counts when absent."""
        if self.robot_evacuations is not None:
            return self.robot_evacuations
        if self.dock_history is None:
            return None
        return self.dock_history.lifetime_evacuations

    @property
    def estimated_distance_feet(self) -> float | None:
        """Travel inferred from the lifetime cleaning area."""
        return estimated_distance_feet(self.area_sqft)

    def maintenance_usage(
        self, threshold: MaintenanceThreshold
    ) -> float | None:
        """Fraction of the limit used since service. Values above one are overdue."""
        if self.maintenance is None or threshold.limit <= 0:
            return None
        record = self.maintenance.get(threshold.category_id)
        if record is None:
            return None
        if threshold.unit is PartUnit.MINUTES:
            used: float | None = record.minutes_since_service
        elif threshold.unit is PartUnit.FEET:
            used = record.estimated_feet_since_service
        else:
            return None
        return None if used is None else used / threshold.limit


def _maintenance_records(
    items: dict[str, MaintenanceFields],
    runtime_minutes: int | None,
    area_sqft: int | None,
) -> Mapping[str, MaintenanceRecord]:
    records: dict[str, MaintenanceRecord] = {}
    total_feet = estimated_distance_feet(area_sqft)
    for part, item in items.items():
        if part not in ("bin", "core", "brushes", "extractor"):
            continue
        baseline = item["runtime"]
        distance = item["distance"]
        months = item["months"]
        if not all(
            type(value) is int for value in (baseline, distance, months)
        ):
            raise TypeError("Expected integer maintenance counters")
        if baseline < 0 or distance < 0:
            raise ValueError(
                "Expected nonnegative maintenance runtime and distance"
            )
        if type(item["notified"]) is not bool:
            raise TypeError("Expected a boolean maintenance notification flag")
        elapsed = None
        if runtime_minutes is not None and runtime_minutes >= baseline:
            elapsed = runtime_minutes - baseline
        traveled = None
        if total_feet is not None and total_feet >= distance:
            traveled = total_feet - distance
        records[part] = MaintenanceRecord(
            recorded_on=_calendar_date(item["date"]),
            runtime_minutes=baseline,
            distance_feet=distance,
            estimated_feet_since_service=traveled,
            months=months,
            notified=item["notified"],
            minutes_since_service=elapsed,
        )
    return MappingProxyType(records)


def parse_robot_lifetime(
    snapshot: ShadowSnapshot,
    *,
    statistics: ShadowSnapshot | None = None,
    robot_id: str | None = None,
) -> RobotLifetime:
    """Read an unnamed shadow or a robot's ro-currentstate and ro-stats pair."""
    current = snapshot["state"]["reported"]
    stats = snapshot if statistics is None else statistics
    reported = stats["state"]["reported"]
    resets: _ResetCounters = reported.get("bbrstinfo", {})
    switches: _SwitchCounters = reported.get("bbswitch", {})
    run: RunCounters = reported.get("bbrun", {})
    missions: _MissionCounters = reported.get("bbmssn", {})
    charges: _ChargeCounters = reported.get("bbchg", {})
    docking: _DockingCounters = reported.get("bbchg3", {})
    runtime: _Runtime = run if statistics is None else {}
    if "runtimeStats" in current:
        runtime = current["runtimeStats"]
    hours = runtime.get("hr")
    minutes = runtime.get("min")
    area = runtime.get("sqft")
    # Classic lifetime area is reported in hundreds of square feet.
    area_sqft = None if area is None else area * 100
    total_minutes = (
        None if hours is None or minutes is None else hours * 60 + minutes
    )
    return RobotLifetime(
        robot_id=robot_id,
        runtime_snapshot_at=datetime.fromtimestamp(snapshot["timestamp"], UTC),
        statistics_snapshot_at=datetime.fromtimestamp(stats["timestamp"], UTC),
        runtime_minutes=total_minutes,
        maintenance=_maintenance_records(
            current["preventativeMaintenance"], total_minutes, area_sqft
        )
        if "preventativeMaintenance" in current
        else None,
        area_sqft=area_sqft,
        cleaning_jobs=missions.get("nMssn"),
        completed_jobs=(
            missions["nMssnOK"]
            if "nMssnOK" in missions
            else missions.get("nMssnOk")
        ),
        cancelled_jobs=missions.get("nMssnC"),
        failed_jobs=missions.get("nMssnF"),
        average_minutes_per_job=missions.get("aMssnM"),
        dirt_events=run.get("nScrubs"),
        optical_dirt_events=run.get("nOpticalDD"),
        piezo_dirt_events=run.get("nPiezoDD"),
        drive_stalls=run.get("nWStll"),
        main_brush_stalls=run.get("nMBStll"),
        constant_bump_events=run.get("nCBump"),
        thermal_protection_events=run.get("nOvertemps"),
        average_cycle_minutes=missions.get("aCycleM"),
        charging_errors=charges.get("nChgErr"),
        navigation=NavigationReadings(
            tracking_percent=reported["bbnav"]["aMtrack"],
            good_landmarks=reported["bbnav"]["nGoodLmrks"],
        )
        if "bbnav" in reported
        else None,
        mission_navigation=MissionNavigation(
            mission_number=reported["mssnNavStats"]["nMssn"],
            mission_id=reported["mssnNavStats"].get("missionId"),
            tracking_percent=reported["mssnNavStats"]["mTrk"],
            good_landmarks=reported["mssnNavStats"]["gLmk"],
            low_surface_quality_percent=reported["mssnNavStats"]["l_squal"],
            high_surface_quality_percent=reported["mssnNavStats"]["h_squal"],
        )
        if "mssnNavStats" in reported
        else None,
        navigation_boots=resets.get("nNavRst"),
        mobility_resets=resets.get("nMobRst"),
        out_of_memory_events=resets.get("nOomRst"),
        bumper_presses=switches.get("nBumper"),
        clean_button_presses=switches.get("nClean"),
        spot_button_presses=switches.get("nSpot"),
        dock_button_presses=switches.get("nDock"),
        wheel_drops=switches.get("nDrops"),
        robot_evacuations=run.get("nEvacs"),
        completed_charges=charges.get("nChgOk"),
        average_charge_minutes=docking.get("avgMin"),
        dockings=docking.get("nAvail"),
        docked_hours=docking.get("hOnDock"),
        dock_knockoffs=charges.get("nKnockoffs"),
        dock_contact_chatter_events=charges.get("nChatters"),
    )


@dataclass(frozen=True, slots=True)
class UnnamedShadow:
    """Values reported together by robots using a single shadow."""

    identity: RobotIdentity
    hardware: RobotHardware
    services: RobotServices
    software: RobotSoftware
    current_state: CurrentState
    settings: RobotSettings
    schedule: RobotSchedule
    connectivity: RobotConnectivity
    lifetime: RobotLifetime

    @property
    def robot_id(self) -> str | None:
        return self.identity.robot_id


def parse_unnamed_shadow(
    snapshot: ShadowSnapshot,
    *,
    robot_id: str | None = None,
    sku: str | None = None,
    smart_maps: Iterable[SmartMap] = (),
) -> UnnamedShadow:
    """Read one shared snapshot. Fields moved to named shadows may be absent."""
    return UnnamedShadow(
        identity=parse_identity(snapshot, robot_id=robot_id),
        hardware=parse_hardware(snapshot, robot_id=robot_id),
        services=parse_services(snapshot, robot_id=robot_id),
        software=parse_software(snapshot, robot_id=robot_id),
        current_state=parse_current_state(
            snapshot, robot_id=robot_id, sku=sku
        ),
        settings=parse_settings(snapshot, robot_id=robot_id),
        schedule=parse_schedule(
            snapshot, robot_id=robot_id, smart_maps=smart_maps
        ),
        connectivity=parse_connectivity(snapshot, robot_id=robot_id),
        lifetime=parse_robot_lifetime(snapshot, robot_id=robot_id),
    )
