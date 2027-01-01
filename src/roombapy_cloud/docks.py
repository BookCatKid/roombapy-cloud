"""Classic dock status, evacuation reports and lifetime counters."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, IntEnum, StrEnum
from types import MappingProxyType
from typing import NotRequired, TypedDict, overload

from ._mission import MissionReference
from ._wire import numeric_flag
from .commands import MissionInitiator, read_mission_initiator
from .sku import SkuType, classify_sku


class DockCapability(StrEnum):
    EVACUATION = "evac"
    FLUID_REPLENISHMENT = "fr"
    PAD_WASH = "pw"
    PAD_DRY = "pd"
    FLUSH_SLUICE = "flush_sluice"


class DockControl(Enum):
    EVACUATE = "evac", DockCapability.EVACUATION
    STOP_EVACUATION = "stopevac", DockCapability.EVACUATION
    REFILL = "flrefill", DockCapability.FLUID_REPLENISHMENT
    STOP_REFILL = "stopflrefill", DockCapability.FLUID_REPLENISHMENT
    WASH_PAD = "washpad", DockCapability.PAD_WASH
    STOP_PAD_WASH = "stoppadwash", DockCapability.PAD_WASH
    DRY_PAD = "drypad", DockCapability.PAD_DRY
    STOP_PAD_DRY = "stoppaddry", DockCapability.PAD_DRY
    FLUSH_SLUICE = "flushsluice", DockCapability.FLUSH_SLUICE


class DockMode(StrEnum):
    """Classic app interpretation of one dock function's reported state."""

    READY = "ready"
    READY_LOW_WATER = "ready_low_water"
    READY_GREY_WATER_HIGH = "ready_grey_water_high"
    STARTING = "starting"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"
    BIN_MISSING = "bin_missing"
    BAG_FULL = "bag_full"
    CLOGGED = "clogged"
    WETTING = "wetting"
    WETTING_COMPLETE = "wetting_complete"
    FLUSHING = "flushing"
    FLUSH_COMPLETE = "flush_complete"
    INTERRUPTED_BY_ROBOT = "interrupted_by_robot"
    INTERRUPTED_BY_MISSION = "interrupted_by_mission"
    INTERRUPTED_BY_USER = "interrupted_by_user"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class DockState(IntEnum):
    """Dock states reported by the Classic SDK.

    The app describes VACUUM_INOPERABLE (352) as a sealing problem and
    PARTIAL_CLOG (355) as a warning that the bag may be getting full.
    The latter still permits evacuation.
    """

    UNKNOWN = 300
    READY = 301
    EVACUATING = 302
    EVACUATION_COMPLETE = 303
    EVACUATION_STOPPING = 304
    UPGRADING = 305
    BAG_MISSING = 350
    CLOGGED = 351
    VACUUM_INOPERABLE = 352
    BAG_FULL = 353
    MOTOR_FAILURE = 354
    PARTIAL_CLOG = 355
    COMMUNICATION_FAILURE = 360
    EVACUATION_REPORT_ERROR = 361
    LIFETIME_REPORT_ERROR = 362
    ALL_REPORTS_ERROR = 363
    HARDWARE_ERROR = 365
    REFILL_UNKNOWN = 400
    REFILL_READY = 401
    REFILL_STARTED = 402
    REFILLING = 403
    REFILL_COMPLETE = 404
    REFILL_INSUFFICIENT_WATER = 405
    REFILL_INVALID_STATE = 449
    TANK_MISSING = 450
    WATER_LEVEL_LOW = 451
    TANK_SENSOR_ERROR = 452
    SNORKEL_INSERTION_FAILED = 453
    REFILL_CLOGGED = 454
    REFILL_PUMP_FAILURE = 455
    INCORRECT_ROBOT_TANK = 456
    REFILL_COMMUNICATION_FAILURE = 457
    SNORKEL_EXTENSION_FAILED = 458
    SNORKEL_RETRACTION_FAILED = 459
    DOCK_TANK_NOT_DECREASING = 460
    ROBOT_TANK_NOT_INCREASING = 461
    REFILL_HARDWARE_ERROR = 462
    DOCK_TANK_DECREASING = 463
    ROBOT_TANK_FILL_TIMEOUT = 464
    WASH_UNKNOWN = 600
    WASH_READY = 601
    WASHING = 602
    WASH_COMPLETE = 603
    WETTING = 604
    WETTING_COMPLETE = 605
    WASH_UPDATING = 606
    FLUSHING = 607
    FLUSH_COMPLETE = 608
    WASH_INVALID_STATE = 649
    CLEAN_WATER_TANK_MISSING = 650
    CLEAN_WATER_LOW = 651
    CLEAN_WATER_SENSOR_ERROR = 652
    GREY_WATER_TANK_MISSING = 653
    GREY_WATER_TANK_FULL = 654
    WASH_HARDWARE_ERROR = 655
    WASH_COMMUNICATION_FAILURE = 660
    GREY_WATER_NOT_DECREASING = 661
    GREY_WATER_NOT_INCREASING = 662
    CLEAN_WATER_DECREASING = 663
    GREY_WATER_DECREASING = 664
    WASH_HARDWARE_ISSUE = 665
    WASH_PAD_MISSING = 668
    WASH_ACTUATOR_STALLED = 669
    DRY_UNKNOWN = 700
    DRY_READY = 701
    DRYING = 702
    DRY_COMPLETE = 703
    DRY_INTERRUPTED_BY_ROBOT = 704
    DRY_INTERRUPTED_BY_MISSION = 705
    DRY_INTERRUPTED_BY_USER = 706
    DRY_UPDATING = 707
    DRY_INVALID_STATE = 749
    DRY_MOTOR_STALLED = 750
    DRY_MOTOR_START_FAILED = 751
    DRY_ACTUATOR_STALLED = 752
    PAD_NOT_WASHED = 753
    DRY_MOTOR_FET_FAULT = 754
    DRY_HARDWARE_ERROR = 755
    DRY_PAD_MISSING = 756
    DRY_COMMUNICATION_FAILURE = 757


def _is_error(code: int) -> bool:
    return (
        350 <= code < 400
        or 449 <= code < 551
        or 649 <= code <= 670
        or 749 <= code <= 757
    )


def _error_mode(code: int | None) -> DockMode | None:
    return DockMode.ERROR if code is not None and _is_error(code) else None


def _evacuation_mode(
    state: int | None, bin_present: bool | None
) -> DockMode | None:
    if state is None or state == DockState.UNKNOWN:
        return None
    if bin_present is False:
        return DockMode.BIN_MISSING
    match state:
        case DockState.READY | DockState.UPGRADING | DockState.PARTIAL_CLOG:
            return DockMode.READY
        case (
            DockState.EVACUATING
            | DockState.EVACUATION_COMPLETE
            | DockState.EVACUATION_STOPPING
            | DockState.EVACUATION_REPORT_ERROR
            | DockState.LIFETIME_REPORT_ERROR
            | DockState.ALL_REPORTS_ERROR
        ):
            return DockMode.IN_PROGRESS
        case DockState.BAG_FULL:
            return DockMode.BAG_FULL
        case DockState.CLOGGED:
            return DockMode.CLOGGED
        case (
            DockState.BAG_MISSING
            | DockState.VACUUM_INOPERABLE
            | DockState.MOTOR_FAILURE
            | DockState.COMMUNICATION_FAILURE
            | DockState.HARDWARE_ERROR
        ):
            return DockMode.ERROR
        case _:
            return None


@dataclass(frozen=True, slots=True)
class DockStatus:
    """Dock readings and Classic app modes.

    The app groups evacuation and refill completion with work in progress.
    Use the corresponding state to distinguish completion. A mode does not
    establish that a new command will be accepted.
    """

    known: bool | None
    dock_id: str | None
    sku: str | None
    part_number: str | None
    firmware_version: str | None
    secondary_firmware_version: str | None
    hardware_revision: int | None
    variant_id: int | None
    capabilities: frozenset[DockCapability]
    state: DockState | int | None
    refill_state: DockState | int | None
    pad_wash_state: DockState | int | None
    pad_dry_state: DockState | int | None
    tank_level: int | None
    grey_water_level: int | None
    error_code: int | None
    evacuation_mode: DockMode | None = None
    pad_dry_ends_at: datetime | None = None

    @property
    def supported_commands(self) -> frozenset[DockControl] | None:
        """Reported dock actions, or None without a known dock.

        Support does not imply the dock is ready to act.
        """
        if self.known is not True:
            return None
        return frozenset(
            control
            for control in DockControl
            if control.value[1] in self.capabilities
        )

    def function_state(self, control: DockControl) -> DockState | int | None:
        """Reported state for the dock function controlled by this command."""
        match control:
            case DockControl.EVACUATE | DockControl.STOP_EVACUATION:
                return self.state
            case DockControl.REFILL | DockControl.STOP_REFILL:
                return self.refill_state
            case DockControl.DRY_PAD | DockControl.STOP_PAD_DRY:
                return self.pad_dry_state
            case (
                DockControl.WASH_PAD
                | DockControl.STOP_PAD_WASH
                | DockControl.FLUSH_SLUICE
            ):
                return self.pad_wash_state

    @property
    def sku_type(self) -> SkuType | None:
        """Classify the reported dock SKU independently of the robot and dock state."""
        return None if self.sku is None else classify_sku(self.sku)

    def _water_mode(self, *, washing: bool) -> DockMode:
        if self.tank_level is not None and self.tank_level < 31:
            return DockMode.READY_LOW_WATER
        if (
            washing
            and self.grey_water_level is not None
            and self.grey_water_level >= 70
        ):
            return DockMode.READY_GREY_WATER_HIGH
        return DockMode.READY

    @property
    def refill_mode(self) -> DockMode | None:
        match self.refill_state:
            case DockState.REFILL_READY:
                return self._water_mode(washing=False)
            case DockState.REFILL_STARTED:
                return DockMode.STARTING
            case DockState.REFILLING | DockState.REFILL_COMPLETE:
                return DockMode.IN_PROGRESS
            case (
                DockState.REFILL_UNKNOWN
                | DockState.REFILL_COMMUNICATION_FAILURE
            ):
                return DockMode.UNAVAILABLE
            case _:
                return _error_mode(self.refill_state)

    @property
    def pad_wash_mode(self) -> DockMode | None:
        match self.pad_wash_state:
            case DockState.WASH_READY:
                return self._water_mode(washing=True)
            case DockState.WASHING:
                return DockMode.IN_PROGRESS
            case DockState.WASH_COMPLETE:
                return DockMode.COMPLETE
            case DockState.WETTING:
                return DockMode.WETTING
            case DockState.WETTING_COMPLETE:
                return DockMode.WETTING_COMPLETE
            case DockState.WASH_UPDATING:
                return DockMode.UNAVAILABLE
            case DockState.FLUSHING:
                return DockMode.FLUSHING
            case DockState.FLUSH_COMPLETE:
                return DockMode.FLUSH_COMPLETE
            case _:
                return _error_mode(self.pad_wash_state)

    @property
    def pad_dry_mode(self) -> DockMode | None:
        match self.pad_dry_state:
            case DockState.DRY_READY:
                return DockMode.READY
            case DockState.DRYING:
                return DockMode.IN_PROGRESS
            case DockState.DRY_COMPLETE:
                return DockMode.COMPLETE
            case DockState.DRY_INTERRUPTED_BY_ROBOT:
                return DockMode.INTERRUPTED_BY_ROBOT
            case DockState.DRY_INTERRUPTED_BY_MISSION:
                return DockMode.INTERRUPTED_BY_MISSION
            case DockState.DRY_INTERRUPTED_BY_USER:
                return DockMode.INTERRUPTED_BY_USER
            case DockState.DRY_UPDATING:
                return DockMode.UNAVAILABLE
            case _:
                return _error_mode(self.pad_dry_state)

    @property
    def error_states(self) -> tuple[DockState | int, ...]:
        """Function states in the app's error ranges, separate from the common error code."""
        return tuple(
            code
            for code in (
                self.state,
                self.refill_state,
                self.pad_wash_state,
                self.pad_dry_state,
            )
            if code is not None and _is_error(code)
        )


class DockFields(TypedDict, total=False):
    known: bool | int | float
    id: str | None
    sku: str
    pn: str | None
    fwVer: str | None
    fwVerSec: str | None
    hwRev: int | None
    varID: int | None
    cap: dict[str, int]
    state: int | None
    frState: int
    pwState: int
    pdState: int
    pdEndTm: int
    tankLvl: int
    gwTankLvl: int
    error: int


@overload
def read_dock_state(code: int) -> DockState | int: ...


@overload
def read_dock_state(code: None) -> None: ...


def read_dock_state(code: int | None) -> DockState | int | None:
    if code is None:
        return None
    if type(code) is not int:
        raise TypeError("Expected a numeric dock state")
    return DockState(code) if code in DockState else code


def read_dock(
    row: DockFields, *, bin_present: bool | None, timestamp: int
) -> DockStatus:
    flags = row.get("cap", {})
    capabilities: set[DockCapability] = set()
    for capability in (
        DockCapability.EVACUATION,
        DockCapability.FLUID_REPLENISHMENT,
        DockCapability.PAD_WASH,
        DockCapability.PAD_DRY,
    ):
        code = flags.get(capability.value)
        if code is not None and type(code) is not int:
            raise TypeError("Expected an integer dock capability")
        if code == 1:
            capabilities.add(capability)
    state = read_dock_state(row.get("state"))
    if state is not None:
        capabilities.add(DockCapability.EVACUATION)
    if flags.get(DockCapability.PAD_WASH.value) == 2:
        capabilities.update(
            (DockCapability.PAD_WASH, DockCapability.FLUSH_SLUICE)
        )
    dry_state = read_dock_state(row.get("pdState"))
    dry_end = row.get("pdEndTm")
    ends_at = None
    if dry_state == DockState.DRYING and dry_end is not None:
        if type(dry_end) is not int:
            raise TypeError("Expected a pad drying end time in Unix seconds")
        # Classic accepts countdowns from zero through one day.
        if 0 <= dry_end - timestamp <= 86_400:
            ends_at = datetime.fromtimestamp(dry_end, UTC)
    return DockStatus(
        known=numeric_flag(row.get("known")),
        dock_id=row.get("id"),
        sku=row.get("sku"),
        part_number=row.get("pn"),
        firmware_version=row.get("fwVer"),
        secondary_firmware_version=row.get("fwVerSec"),
        hardware_revision=row.get("hwRev"),
        variant_id=row.get("varID"),
        capabilities=frozenset(capabilities),
        state=state,
        evacuation_mode=_evacuation_mode(state, bin_present),
        refill_state=read_dock_state(row.get("frState")),
        pad_wash_state=read_dock_state(row.get("pwState")),
        pad_dry_state=dry_state,
        pad_dry_ends_at=ends_at,
        tank_level=row.get("tankLvl"),
        grey_water_level=row.get("gwTankLvl"),
        error_code=row.get("error"),
    )


@dataclass(frozen=True, slots=True)
class EvacuationReport:
    """One evacuation and its initiating source.

    The source can differ from the cleaning request. Manual evacuations
    may have no mission number. raw_initiator retains the reported code.
    """

    dock_id: str
    dock_sku: str | None
    dock_part_number: str | None
    dock_version: str
    robot_id: str
    initiator: MissionInitiator
    raw_initiator: str
    mission_number: int | None
    dock_state: DockState | int
    reported_at: datetime
    full: bool
    full_transition: bool

    @property
    def mission_error(self) -> DockState | int | None:
        """Return the event's mission error, excluding status and reporting codes."""
        state = self.dock_state
        if state <= 0 or DockState.UNKNOWN <= state <= DockState.UPGRADING:
            return None
        if state in (
            DockState.PARTIAL_CLOG,
            DockState.EVACUATION_REPORT_ERROR,
            DockState.LIFETIME_REPORT_ERROR,
            DockState.ALL_REPORTS_ERROR,
        ):
            return None
        return state


@dataclass(frozen=True, slots=True)
class DockLifetime:
    """Lifetime counters for one dock.

    last_software_update is read from Unix-second lastSwDate.
    raw_total_evacuation_time has an unverified unit; motor_count is a
    vendor-specific diagnostic counter with unverified increment semantics.
    """

    dock_id: str
    dock_version: str
    last_software_update: datetime | None
    total_evacuations: int
    raw_total_evacuation_time: int
    total_dockings: int
    motor_count: int
    evacuations_since_bag_full: int


@dataclass(frozen=True, slots=True)
class DockHistory:
    """Reported events and counters. An omitted collection is unknown."""

    reports: tuple[EvacuationReport, ...] | None
    lifetime: tuple[DockLifetime, ...] | None
    robot_id: str | None = None

    _by_robot: dict[str, dict[int, tuple[EvacuationReport, ...]]] = field(
        init=False, default_factory=dict, compare=False
    )

    def __post_init__(self) -> None:
        groups: dict[tuple[str, int], list[EvacuationReport]] = {}
        for report in self.reports or ():
            if report.mission_number is not None:
                key = report.robot_id, report.mission_number
                groups.setdefault(key, []).append(report)
        for (robot_id, number), reports in groups.items():
            self._by_robot.setdefault(robot_id, {})[number] = tuple(reports)

    @property
    def lifetime_evacuations(self) -> int | None:
        """Sum of the returned dock counters across all reported docks."""
        if self.lifetime is None:
            return None
        return sum(dock.total_evacuations for dock in self.lifetime)

    def reports_by_mission(
        self, robot_id: str | None
    ) -> Mapping[int, tuple[EvacuationReport, ...]] | None:
        """Look up a robot's reports by mission, retaining service order."""
        if self.reports is None:
            return None
        if not robot_id:
            raise ValueError(
                "A robot ID is required to match evacuation reports"
            )
        if self.robot_id is not None and robot_id != self.robot_id:
            raise ValueError("Dock history belongs to another robot")
        return MappingProxyType(self._by_robot.get(robot_id, {}))

    def reports_for(
        self, mission: MissionReference
    ) -> tuple[EvacuationReport, ...] | None:
        """Match by robot and mission number within this history window."""
        groups = self.reports_by_mission(mission.robot_id)
        return None if groups is None else groups.get(mission.number, ())


class EvacuationRecord(TypedDict):
    dockId: str
    dockSku: NotRequired[str | None]
    dockPn: NotRequired[str | None]
    dockVer: str
    robotId: str
    evacType: str
    nMssn: NotRequired[int | None]
    state: int
    timestamp: int
    full: bool
    fullTransition: bool


class DockLifetimeRecord(TypedDict):
    dockId: str
    dockVer: str
    lastSwDate: NotRequired[int | None]
    totalEvacs: int
    totalEvacTime: int
    numDocks: int
    motorCount: int
    evacsSinceBagFull: int


class DockHistoryRecord(TypedDict, total=False):
    EvacReports: list[EvacuationRecord]
    LifetimeData: list[DockLifetimeRecord]


def _report(row: EvacuationRecord) -> EvacuationReport:
    sku = row.get("dockSku")
    part = row.get("dockPn")
    if not isinstance(sku, str) and not isinstance(part, str):
        raise TypeError("Expected a dock SKU or part number")
    if type(row["state"]) is not int or type(row["timestamp"]) is not int:
        raise TypeError("Expected integer dock state and timestamp")
    if (
        type(row["full"]) is not bool
        or type(row["fullTransition"]) is not bool
    ):
        raise TypeError("Expected boolean dock fullness flags")
    number = row.get("nMssn")
    if number is not None and type(number) is not int:
        raise TypeError("Expected a numeric mission number")
    return EvacuationReport(
        dock_id=row["dockId"],
        dock_sku=sku if isinstance(sku, str) else None,
        dock_part_number=part if isinstance(part, str) else None,
        dock_version=row["dockVer"],
        robot_id=row["robotId"],
        initiator=read_mission_initiator(row["evacType"]),
        raw_initiator=row["evacType"],
        mission_number=None if number == -1 else number,
        dock_state=read_dock_state(row["state"]),
        reported_at=datetime.fromtimestamp(row["timestamp"], UTC),
        full=row["full"],
        full_transition=row["fullTransition"],
    )


def _lifetime(row: DockLifetimeRecord) -> DockLifetime:
    for key in (
        "totalEvacs",
        "totalEvacTime",
        "numDocks",
        "motorCount",
        "evacsSinceBagFull",
    ):
        if type(row[key]) is not int:
            raise TypeError(f"Expected an integer for {key}")
    updated = row.get("lastSwDate")
    return DockLifetime(
        dock_id=row["dockId"],
        dock_version=row["dockVer"],
        last_software_update=None
        if updated is None
        else datetime.fromtimestamp(updated, UTC),
        total_evacuations=row["totalEvacs"],
        raw_total_evacuation_time=row["totalEvacTime"],
        total_dockings=row["numDocks"],
        motor_count=row["motorCount"],
        evacuations_since_bag_full=row["evacsSinceBagFull"],
    )


def parse_dock_history(
    response: DockHistoryRecord, *, robot_id: str | None = None
) -> DockHistory:
    """Read the two independent arrays in a Classic evacuation history response."""
    if "EvacReports" not in response and "LifetimeData" not in response:
        raise TypeError("Expected a Classic dock history response")
    return DockHistory(
        robot_id=robot_id,
        reports=tuple(_report(row) for row in response["EvacReports"])
        if "EvacReports" in response
        else None,
        lifetime=tuple(_lifetime(row) for row in response["LifetimeData"])
        if "LifetimeData" in response
        else None,
    )
