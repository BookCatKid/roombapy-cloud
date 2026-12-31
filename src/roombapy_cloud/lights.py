"""Classic lighting choices from a robot's product profile."""

from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import TypedDict


class ChargingLightPattern(IntEnum):
    DOCKING_AND_CHARGING = 0
    DOCKING_ONLY = 1
    NO_STATUS_LIGHTS = 2


class LightSetting(StrEnum):
    CHARGING_RING = "charge_lr_pattern"
    DISPLAY = "display_light"


@dataclass(frozen=True, slots=True)
class LightOption:
    """A device-specific light code, independent of its position in the app."""

    setting: LightSetting
    code: int
    robot_id: str = field(repr=False, kw_only=True)

    def __post_init__(self) -> None:
        if isinstance(self.code, ChargingLightPattern):
            if self.setting is not LightSetting.CHARGING_RING:
                raise ValueError(
                    "A charging pattern cannot control the display"
                )
            return
        if not -(2**31) <= self.code < 2**31:
            raise ValueError(
                "Light code does not fit the app's signed integer"
            )


class LightPreferenceRecord(TypedDict):
    type: str
    format: str
    values: list[int]


def parse_light_options(
    preference: LightPreferenceRecord, *, robot_id: str
) -> tuple[LightOption, ...]:
    """Read one resolved light preference in the product profile's display order."""
    setting = LightSetting(preference["type"])
    if preference["format"] != "integer":
        raise ValueError("Expected integer light options")
    if any(type(value) is not int for value in preference["values"]):
        raise TypeError("Expected integer light codes")
    return tuple(
        LightOption(setting, value, robot_id=robot_id)
        for value in preference["values"]
    )
