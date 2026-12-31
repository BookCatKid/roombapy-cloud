"""Classic lighting choices from a robot's product profile."""

from enum import IntEnum


class ChargingLightPattern(IntEnum):
    DOCKING_AND_CHARGING = 0
    DOCKING_ONLY = 1
    NO_STATUS_LIGHTS = 2
