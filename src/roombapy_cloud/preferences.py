"""Persistent robot settings and per-run cleaning preferences."""

from dataclasses import dataclass
from enum import Enum
from typing import Self

from .modes import OperatingMode
from .pads import PadWetness


class NavigationStrategy(Enum):
    """Cleaning path selection on the original Roomba Combo."""

    RANDOM = 0
    SYSTEMATIC = 1


class CleaningPasses(Enum):
    """Cleaning pass selection. Automatic mode is a persistent setting."""

    AUTO = False, False
    SINGLE = False, True
    DOUBLE = True, True

    @classmethod
    def explicit(
        cls, two_pass: bool | None, automatic_passes_disabled: bool | None
    ) -> Self | None:
        """Return a single or double pass only when explicitly selected."""
        if automatic_passes_disabled is not True or two_pass is None:
            return None
        return cls((two_pass, automatic_passes_disabled))


class VacuumPower(Enum):
    """Power selection, encoded as carpetBoost and vacHigh."""

    LOW = False, False
    NORMAL = True, False
    HIGH = False, True


@dataclass(frozen=True, slots=True, kw_only=True)
class CleaningPreferences:
    """Options for a new cleaning. Omitted settings are left to the robot."""

    passes: CleaningPasses | None = None
    vacuum_power: VacuumPower | None = None
    careful_drive: bool | None = None
    operating_mode: OperatingMode | None = None
    pad_wetness: PadWetness | None = None
    scrub: bool | None = None

    def __post_init__(self) -> None:
        if self.passes is CleaningPasses.AUTO:
            raise ValueError("Automatic passes are a persistent setting")
        mode = self.operating_mode
        if mode is not None and mode not in (
            OperatingMode.VACUUMING,
            OperatingMode.MOPPING,
            OperatingMode.VACUUMING | OperatingMode.MOPPING,
        ):
            raise ValueError("Expected vacuuming, mopping or both")
