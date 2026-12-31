"""Faults from Classic live status and mission history."""

from dataclasses import dataclass
from enum import StrEnum, auto

from .docks import DockState, EvacuationReport
from .modes import MissionPhase
from .readiness import ReadinessReason
from .sku import SkuType


class FaultKind(StrEnum):
    STUCK = auto()
    CHARGING = auto()
    START_REFUSAL = auto()
    DOCK = auto()
    MESSAGE = auto()


class FaultReason(StrEnum):
    UNKNOWN = auto()
    LEFT_WHEEL_OFF_FLOOR = auto()
    RIGHT_WHEEL_OFF_FLOOR = auto()
    BOTH_WHEELS_OFF_FLOOR = auto()
    LEFT_WHEEL_STUCK = auto()
    RIGHT_WHEEL_STUCK = auto()
    LEFT_WHEEL_ERROR = auto()
    RIGHT_WHEEL_ERROR = auto()
    BRUSHES_NEED_CLEANING = auto()
    NEAR_CLIFF = auto()
    CLIFF_SENSOR = auto()
    BIN = auto()
    BIN_MISSING = auto()
    BUMPER_STUCK = auto()
    REBOOTED = auto()
    REBOOT_REQUIRED = auto()
    ROBOT_MOVED = auto()
    PATH_BLOCKED = auto()
    DOCKING = auto()
    UNDOCKING = auto()
    NAVIGATION = auto()
    BATTERY_NOT_DETECTED = auto()
    BATTERY = auto()
    CHARGING = auto()
    CHARGING_CONTACTS_NEED_CLEANING = auto()
    VACUUM = auto()
    SOFTWARE_UPDATE = auto()
    MAP = auto()
    PAD_MISSING = auto()
    BIN_OR_SENSORS_NEED_CLEANING = auto()
    TANK_LOW = auto()
    TIMEOUT = auto()
    LOCALIZATION = auto()
    PUMP = auto()
    LID_OPEN = auto()
    LOW_BATTERY = auto()
    DIRTY_PAD = auto()
    HARDWARE = auto()
    LOW_MEMORY = auto()
    CAMERA = auto()
    DOCK_NOT_FOUND = auto()
    PAD_TYPE_CHANGED = auto()
    CLEANING_LIMIT = auto()
    VISION_BOARD = auto()
    MOP_ARM = auto()
    MOP_ARM_STUCK = auto()
    ROBOT_STALLED = auto()
    CARPET_DETECTION = auto()
    VIEWPOINT_UNREACHABLE = auto()
    TANK_LEAK = auto()
    FLUID_SENSOR = auto()
    INCOMPATIBLE_CLEANING_HEAD = auto()
    LEFT_SIDE_BRUSH_STALLED = auto()
    RIGHT_SIDE_BRUSH_STALLED = auto()
    SUBSCRIPTION_EXPIRED = auto()
    MAP_UNAVAILABLE = auto()
    BLADES_STALLED = auto()
    LEFT_BLADE_STALLED = auto()
    RIGHT_BLADE_STALLED = auto()
    CUTTING_DECK_OBSTRUCTED = auto()
    OUTSIDE_BOUNDARY = auto()
    TILTED = auto()
    ROLLED_OVER = auto()
    EMERGENCY_STOP = auto()
    HANDLE_LIFTED = auto()
    LOW_BEACON_COUNT = auto()
    BRIDGE_NOT_CONFINED = auto()
    BRIDGE_OUT_OF_DOCK_RANGE = auto()
    BRIDGE_OUT_OF_YARD_RANGE = auto()
    WHEEL_MOTOR_TOO_HOT = auto()
    WHEEL_MOTOR_TOO_COLD = auto()
    BLADE_MOTOR_TOO_HOT = auto()
    BLADE_MOTOR_TOO_COLD = auto()
    FLEET_DISABLED = auto()
    RAIN_FORECAST = auto()
    SCHEDULE_CONFLICT_WITH_DO_NOT_DISTURB = auto()
    LOW_BATTERY_OFF_DOCK = auto()


@dataclass(frozen=True, slots=True)
class MissionFault:
    """A Classic fault. The app's error number is scoped to its kind.

    Start refusals can carry a ReadinessReason and dock errors a DockState.
    Original codes remain on the mission, live status or evacuation report.
    """

    kind: FaultKind
    number: int | None
    reason: FaultReason | ReadinessReason | DockState


# Classic MissionStatusProvider classifies live robot errors independently of readiness.
FATAL_MISSION_ERRORS = frozenset(
    {
        7,
        8,
        10,
        11,
        12,
        15,
        16,
        17,
        18,
        21,
        23,
        25,
        38,
        42,
        44,
        46,
        48,
        1010,
        1011,
        1013,
        1019,
    }
)


_STUCK = {
    1: FaultReason.LEFT_WHEEL_OFF_FLOOR,
    2: FaultReason.BRUSHES_NEED_CLEANING,
    3: FaultReason.RIGHT_WHEEL_OFF_FLOOR,
    4: FaultReason.LEFT_WHEEL_STUCK,
    5: FaultReason.RIGHT_WHEEL_STUCK,
    6: FaultReason.NEAR_CLIFF,
    7: FaultReason.LEFT_WHEEL_ERROR,
    8: FaultReason.BIN,
    9: FaultReason.BUMPER_STUCK,
    10: FaultReason.RIGHT_WHEEL_ERROR,
    11: FaultReason.BIN,
    12: FaultReason.CLIFF_SENSOR,
    13: FaultReason.BOTH_WHEELS_OFF_FLOOR,
    14: FaultReason.BIN_MISSING,
    15: FaultReason.REBOOTED,
    16: FaultReason.ROBOT_MOVED,
    17: FaultReason.PATH_BLOCKED,
    18: FaultReason.DOCKING,
    19: FaultReason.UNDOCKING,
    20: FaultReason.DOCKING,
    21: FaultReason.REBOOTED,
    22: FaultReason.NAVIGATION,
    23: FaultReason.BATTERY_NOT_DETECTED,
    24: FaultReason.NAVIGATION,
    25: FaultReason.REBOOT_REQUIRED,
    26: FaultReason.VACUUM,
    27: FaultReason.VACUUM,
    28: FaultReason.UNKNOWN,
    29: FaultReason.SOFTWARE_UPDATE,
    30: FaultReason.VACUUM,
    31: FaultReason.REBOOT_REQUIRED,
    32: FaultReason.MAP,
    33: FaultReason.PATH_BLOCKED,
    34: FaultReason.REBOOT_REQUIRED,
    35: FaultReason.PAD_MISSING,
    36: FaultReason.BIN_OR_SENSORS_NEED_CLEANING,
    37: FaultReason.TANK_LOW,
    38: FaultReason.UNKNOWN,
    39: FaultReason.REBOOT_REQUIRED,
    40: FaultReason.NAVIGATION,
    41: FaultReason.TIMEOUT,
    42: FaultReason.LOCALIZATION,
    43: FaultReason.NAVIGATION,
    44: FaultReason.PUMP,
    45: FaultReason.LID_OPEN,
    46: FaultReason.LOW_BATTERY,
    47: FaultReason.REBOOT_REQUIRED,
    48: FaultReason.PATH_BLOCKED,
    52: FaultReason.DIRTY_PAD,
    65: FaultReason.HARDWARE,
    66: FaultReason.LOW_MEMORY,
    68: FaultReason.CAMERA,
    69: FaultReason.DOCK_NOT_FOUND,
    73: FaultReason.PAD_TYPE_CHANGED,
    74: FaultReason.CLEANING_LIMIT,
    75: FaultReason.NAVIGATION,
    76: FaultReason.HARDWARE,
    88: FaultReason.NAVIGATION,
    99: FaultReason.NAVIGATION,
    1003: FaultReason.VISION_BOARD,
    1007: FaultReason.MOP_ARM,
    1008: FaultReason.MOP_ARM_STUCK,
    1009: FaultReason.ROBOT_STALLED,
    1010: FaultReason.PATH_BLOCKED,
    1011: FaultReason.CARPET_DETECTION,
    1012: FaultReason.VIEWPOINT_UNREACHABLE,
    1013: FaultReason.TANK_LEAK,
    1014: FaultReason.FLUID_SENSOR,
    1015: FaultReason.FLUID_SENSOR,
    1019: FaultReason.INCOMPATIBLE_CLEANING_HEAD,
}


_HISTORY_ONLY = {
    54: FaultReason.BLADES_STALLED,
    55: FaultReason.LEFT_BLADE_STALLED,
    56: FaultReason.RIGHT_BLADE_STALLED,
    57: FaultReason.CUTTING_DECK_OBSTRUCTED,
    58: FaultReason.OUTSIDE_BOUNDARY,
    59: FaultReason.TILTED,
    60: FaultReason.ROLLED_OVER,
    62: FaultReason.EMERGENCY_STOP,
    63: FaultReason.HARDWARE,
    67: FaultReason.HANDLE_LIFTED,
    70: FaultReason.LOW_BEACON_COUNT,
    78: FaultReason.LEFT_WHEEL_ERROR,
    79: FaultReason.RIGHT_WHEEL_ERROR,
    89: FaultReason.TIMEOUT,
    91: FaultReason.BRIDGE_NOT_CONFINED,
    92: FaultReason.BRIDGE_OUT_OF_DOCK_RANGE,
    93: FaultReason.BRIDGE_OUT_OF_YARD_RANGE,
    94: FaultReason.WHEEL_MOTOR_TOO_HOT,
    95: FaultReason.WHEEL_MOTOR_TOO_COLD,
    96: FaultReason.BLADE_MOTOR_TOO_HOT,
    97: FaultReason.BLADE_MOTOR_TOO_COLD,
    98: FaultReason.FLEET_DISABLED,
    1000: FaultReason.LEFT_SIDE_BRUSH_STALLED,
    1001: FaultReason.RIGHT_SIDE_BRUSH_STALLED,
    1002: FaultReason.SUBSCRIPTION_EXPIRED,
    1004: FaultReason.MAP_UNAVAILABLE,
}


def _robot_fault(code: int) -> MissionFault | None:
    if 101 <= code <= 121:
        if code in (104, 105, 119, 121):
            reason = FaultReason.CHARGING_CONTACTS_NEED_CLEANING
        elif code == 101:
            reason = FaultReason.BATTERY_NOT_DETECTED
        elif code == 103:
            reason = FaultReason.CHARGING
        else:
            reason = FaultReason.BATTERY
        return MissionFault(FaultKind.CHARGING, code - 100, reason)
    if code in _STUCK:
        return MissionFault(FaultKind.STUCK, code, _STUCK[code])
    return None


def mission_fault(phase: MissionPhase, code: int) -> MissionFault | None:
    """Interpret reported errors only in a fault phase."""
    if phase not in (MissionPhase.STUCK, MissionPhase.CHARGING_ERROR):
        return None
    fault = _robot_fault(code)
    if fault is not None:
        return fault
    kind = (
        FaultKind.STUCK if phase is MissionPhase.STUCK else FaultKind.CHARGING
    )
    return MissionFault(kind, None, FaultReason.UNKNOWN)


def reported_fault(
    code: int | None,
    model: SkuType | None,
    reports: tuple[EvacuationReport, ...] | None = None,
) -> MissionFault | None:
    """Decode a reported fault. Only mission summaries supply fallback dock reports."""
    if code is None or code <= 0:
        for report in reports or ():
            state = report.mission_error
            if state is not None:
                return MissionFault(
                    FaultKind.DOCK,
                    int(state),
                    state
                    if isinstance(state, DockState)
                    else FaultReason.UNKNOWN,
                )
        return None
    if model is SkuType.WICHITA:
        if code in (85, 86):
            return MissionFault(
                FaultKind.STUCK, code, FaultReason.PATH_BLOCKED
            )
        if code == 255:
            return MissionFault(
                FaultKind.START_REFUSAL, code, ReadinessReason.NOT_DOCKED
            )
    if code == 252:
        return MissionFault(
            FaultKind.START_REFUSAL,
            252 if model is SkuType.WICHITA else 52,
            FaultReason.RAIN_FORECAST,
        )
    if code == 270:
        return MissionFault(
            FaultKind.START_REFUSAL,
            70,
            FaultReason.SCHEDULE_CONFLICT_WITH_DO_NOT_DISTURB,
        )
    # Firmware retains the 200 offset in pauseId and removes it for live notReady.
    if 201 <= code <= 299 and code - 200 in ReadinessReason:
        return MissionFault(
            FaultKind.START_REFUSAL, code - 200, ReadinessReason(code - 200)
        )
    if 350 <= code <= 355 or code == 360:
        return MissionFault(FaultKind.DOCK, code, DockState(code))
    if code == 8986:
        return MissionFault(
            FaultKind.MESSAGE, 1, FaultReason.LOW_BATTERY_OFF_DOCK
        )
    if code in _HISTORY_ONLY:
        return MissionFault(FaultKind.STUCK, code, _HISTORY_ONLY[code])
    return _robot_fault(code)
