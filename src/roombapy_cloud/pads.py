"""Classic mop pad categories, wetness levels and cleaning overlap."""

from enum import IntEnum, StrEnum
from typing import Self, TypedDict


class PadCategory(StrEnum):
    DISPOSABLE_DRY = "dispdry"
    DISPOSABLE_WET = "dispwet"
    REUSABLE_DRY = "reusabledry"
    REUSABLE_WET = "reusablewet"
    PLATE = "padplate"
    NO_PAD = "nopad"
    UNDETERMINED = "undetermined"
    INVALID = "invalid"

    @classmethod
    def from_report(cls, value: str | None) -> Self | str | None:
        """Normalize known pad names and preserve unrecognized readings."""
        if value is None:
            return None
        category = value.lower()
        return cls(category) if category in cls else value


class PassOverlap(IntEnum):
    """Preset overlap percentages between adjacent cleaning paths."""

    EXTENDED_CLEAN = 25
    DETAIL_CLEAN = 67
    DEEP_CLEAN = 85

    @classmethod
    def preset(cls, percent: int | None) -> Self | None:
        """Classic history recognizes only the three named presets."""
        return cls(percent) if percent is not None and percent in cls else None

    @classmethod
    def percentage(cls, percent: int | None) -> Self | int | None:
        """Settings and room commands also carry custom percentages."""
        preset = cls.preset(percent)
        return percent if preset is None else preset


class PadWetness(IntEnum):
    DAMP = 1
    MODERATE = 2
    WET = 3


class PadWetnessFields(TypedDict, total=False):
    disposable: int
    reusable: int
    padPlate: int


def read_wetness_level(level: int | None) -> PadWetness | int | None:
    if level is None:
        return None
    if type(level) is not int:
        raise TypeError("Expected an integer pad wetness level")
    return PadWetness(level) if level in PadWetness else level


class _WetnessLevels(TypedDict):
    disposable_pad_wetness: PadWetness | int | None
    reusable_pad_wetness: PadWetness | int | None
    pad_plate_wetness: PadWetness | int | None


def read_wetness(raw: PadWetnessFields) -> _WetnessLevels:
    return {
        "disposable_pad_wetness": read_wetness_level(raw.get("disposable")),
        "reusable_pad_wetness": read_wetness_level(raw.get("reusable")),
        "pad_plate_wetness": read_wetness_level(raw.get("padPlate")),
    }
