"""Operating mode flags used in capabilities, requests and live state."""

from collections.abc import Mapping
from enum import IntEnum, IntFlag, StrEnum
from types import MappingProxyType


class MissionCycle(StrEnum):
    """The job the robot is performing, independent of its current phase."""

    NONE = "none"
    CLEAN = "clean"
    SPOT = "spot"
    QUICK = "quick"
    DOCK = "dock"
    MANUAL = "manual"
    EVACUATE = "evac"
    DOCK_UPGRADE = "dockupg"
    TRAIN = "train"
    TIDY_UP = "tidy"
    MONITOR = "monitor"
    UNKNOWN = "unknown"

    @classmethod
    def from_report(cls, value: str) -> "MissionCycle":
        return cls(value) if value in cls else cls.UNKNOWN

    @property
    def cleaning(self) -> bool:
        """Whether Classic treats the job as a cleaning or mapping run."""
        return self in (
            self.CLEAN,
            self.SPOT,
            self.QUICK,
            self.TRAIN,
            self.TIDY_UP,
        )


class MissionPhase(StrEnum):
    """Current activity. STOPPED can mean paused during a cleaning cycle."""

    STOPPED = "stop"
    CHARGING = "charge"
    RUNNING = "run"
    STUCK = "stuck"
    POST_MISSION_DOCK_RETURN = "hmPostMsn"
    MID_MISSION_CHARGING = "hmMidMsn"
    USER_DOCK_COMMAND = "hmUsrDock"
    USER_CHARGE_COMMAND = "hmUsrChrg"
    CHARGING_ERROR = "chgerr"
    EVACUATING = "evac"
    REFILLING = "refill"
    WASHING_PAD = "padWash"
    UNKNOWN = "unknown"

    @classmethod
    def from_report(cls, value: str) -> "MissionPhase":
        if value == "chargingerror":
            return cls.CHARGING_ERROR
        return cls(value) if value in cls else cls.UNKNOWN


class ObstacleAvoidance(IntEnum):
    """Classic robot-wide preference. OFF can still allow dock detection."""

    AUTOMATIC = 0
    OFF = 1


class ObstacleSensitivity(StrEnum):
    """Per-category obstacle detection sensitivity (Ruby PbODOASensitivity)."""

    OFF = "off"
    HIGH = "high"
    MID = "mid"
    LOW = "low"
    UNKNOWN = "unknown"


_OBSTACLE_SENSITIVITIES = {
    0: ObstacleSensitivity.OFF,
    1: ObstacleSensitivity.HIGH,
    2: ObstacleSensitivity.MID,
    3: ObstacleSensitivity.LOW,
}


def read_obstacle_sensitivities(
    raw: dict[str, int] | None,
) -> Mapping[str, ObstacleSensitivity] | None:
    if raw is None:
        return None
    return MappingProxyType(
        {
            category: _OBSTACLE_SENSITIVITIES.get(
                code, ObstacleSensitivity.UNKNOWN
            )
            for category, code in raw.items()
        }
    )


class OperatingMode(IntFlag):
    """Simultaneous robot operations. Unknown bits are preserved."""

    TRAVELING = 1
    VACUUMING = 2
    MOPPING = 4
    VIDEO_STREAMING = 8
    AIR_PURIFYING = 16
    COMBO_BIN_CLEANING = 32
    SCRUBBING = 64
    MOWING = 128
    MOP_ONLY = 256


def read_operating_mode(value: int | None) -> OperatingMode | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative operating mode bitmask")
    return OperatingMode(value)
