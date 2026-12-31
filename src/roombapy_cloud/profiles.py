"""Product profiles bundled with Classic Android 7.18."""

from dataclasses import dataclass
from enum import IntEnum

from .lights import ChargingLightPattern
from .pads import PadWetness


class SuctionLevel(IntEnum):
    """Discrete suction settings on Congo and Indus robots."""

    LOW = 1
    MEDIUM = 2
    HIGH = 3
    TURBO = 4


@dataclass(frozen=True, slots=True)
class ProductProfile:
    """App choices for a SKU family. Device reports determine actual availability."""

    category_id: str
    has_child_lock_setting: bool = False
    charging_light_patterns: tuple[ChargingLightPattern, ...] = ()
    suction_levels: tuple[SuctionLevel, ...] = ()
    pad_plate_wetness_levels: tuple[PadWetness, ...] = ()


_CONGO_LEVELS = (SuctionLevel.LOW, SuctionLevel.MEDIUM, SuctionLevel.HIGH)
_INDUS_LEVELS = (*_CONGO_LEVELS, SuctionLevel.TURBO)
_PLATE_LEVELS = (PadWetness.DAMP, PadWetness.MODERATE, PadWetness.WET)
_RING = (
    ChargingLightPattern.DOCKING_AND_CHARGING,
    ChargingLightPattern.DOCKING_ONLY,
    ChargingLightPattern.NO_STATUS_LIGHTS,
)

# Android takes the first matching SKU prefix, including the Q05/Y05 exceptions.
_PROFILES = (
    (("P",), ProductProfile("klaara-p-series", True)),
    (("S9",), ProductProfile("s-series", True, _RING)),
    (("I6", "I7", "I8"), ProductProfile("premium-i-series", True, _RING)),
    (("I1", "I2", "I4"), ProductProfile("value-i-series", True)),
    (("I3", "I5"), ProductProfile("value-i-series-with-lapis", True)),
    (("M6",), ProductProfile("m-series", True, _RING)),
    (("Q05",), ProductProfile("indus-series", True, _RING, _INDUS_LEVELS)),
    (
        ("Y05",),
        ProductProfile(
            "indus-combo-series", True, _RING, _INDUS_LEVELS, _PLATE_LEVELS
        ),
    ),
    (("Q0",), ProductProfile("congo-series", True, _RING, _CONGO_LEVELS)),
    (
        ("Y0",),
        ProductProfile(
            "congo-combo-series", True, _RING, _CONGO_LEVELS, _PLATE_LEVELS
        ),
    ),
    (
        ("J5", "J6", "J7", "J8", "J9", "Q7"),
        ProductProfile("j-series", True, _RING),
    ),
    (
        ("C7", "C9", "Y1", "XST", "X0"),
        ProductProfile("j-series-combo", True, _RING),
    ),
    (("R9",), ProductProfile("900-series")),
    (("R1", "0000000"), ProductProfile("atlantis")),
    (("R67", "R69"), ProductProfile("600-series")),
    (("R89",), ProductProfile("800-series")),
    (("E5", "E6"), ProductProfile("e-series")),
    (("B24",), ProductProfile("altadena")),
    (("4816",), ProductProfile("lapis-bin")),
    (("4826",), ProductProfile("aurora-dock")),
    (("4836",), ProductProfile("boulder-dock")),
)


def product_profile_for_sku(sku: str) -> ProductProfile | None:
    """Return the first Classic product or accessory profile matching this SKU."""
    model = sku.upper()
    for prefixes, profile in _PROFILES:
        if model.startswith(prefixes):
            return profile
    return None
