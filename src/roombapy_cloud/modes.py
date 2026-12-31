"""Operating mode flags used in capabilities, requests and live state."""

from enum import IntEnum, IntFlag


class ObstacleAvoidance(IntEnum):
    """Classic robot-wide preference. OFF can still allow dock detection."""

    AUTOMATIC = 0
    OFF = 1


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
