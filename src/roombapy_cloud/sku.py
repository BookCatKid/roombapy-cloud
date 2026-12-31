"""Device classification used by the Classic app."""

import re
from enum import StrEnum


class SkuType(StrEnum):
    """Classic app categories, independent of firmware and capabilities."""

    UNKNOWN = "Unknown"
    EL_PASO = "ElPaso"
    LAREDO = "Laredo"
    MARCONI = "Marconi"
    HERTZ = "Hertz"
    NINGBO = "Ningbo"
    AERO = "Aero"
    LEWIS = "Lewis"
    SAN_MARINO = "SanMarino"
    SOHO = "Soho"
    SAPPHIRE = "Sapphire"
    RUBY = "Ruby"
    WICHITA = "Wichita"
    ATLANTIS = "Atlantis"
    ALTADENA = "Altadena"
    DAREDEVIL = "Daredevil"
    ELEKTRA = "Elektra"
    EVA = "Eva"
    STINGRAY = "Stingray"
    AIRBENDER_LITE = "AirbenderLite"
    AIRBENDER_PRO = "AirbenderPro"
    LAPIS = "Lapis"
    AURORA = "Aurora"
    BOULDER = "Boulder"
    CONGO_VACUUM = "CongoVacuum"
    CONGO_COMBO = "CongoCombo"


_RULES = (
    (r"R98.*", SkuType.EL_PASO),
    (r"R9[67].*", SkuType.LAREDO),
    (r"R69.*", SkuType.MARCONI),
    (r"R89.*", SkuType.HERTZ),
    (r"R67.*", SkuType.NINGBO),
    (r"E[56].*", SkuType.AERO),
    (r"I[678].*", SkuType.LEWIS),
    (r"M6.*", SkuType.SAN_MARINO),
    (r"S[59].*", SkuType.SOHO),
    (r"[QJ][5-8].*", SkuType.SAPPHIRE),
    (r"J9.*", SkuType.RUBY),
    (r"T72.*", SkuType.WICHITA),
    (r"0{6,7}|R1.*", SkuType.ATLANTIS),
    (r"B24.*", SkuType.ALTADENA),
    (r"I[345].*", SkuType.DAREDEVIL),
    (r"C3.*", SkuType.ELEKTRA),
    (r"I[12].*", SkuType.EVA),
    (r"XST0020|Y(?:115|155|110)020|C[79].*|X0.*", SkuType.STINGRAY),
    (r"A.*", SkuType.AIRBENDER_LITE),
    (r"P.*", SkuType.AIRBENDER_PRO),
    (r"4816.*", SkuType.LAPIS),
    (r"4826.*", SkuType.AURORA),
    (r"4836.*", SkuType.BOULDER),
    (r"Q0.*", SkuType.CONGO_VACUUM),
    (r"Y0.*", SkuType.CONGO_COMBO),
)


def classify_sku(sku: str) -> SkuType:
    """Return the Classic app's category for an unmodified SKU, or UNKNOWN."""
    for pattern, category in _RULES:
        if re.fullmatch(pattern, sku, re.ASCII | re.IGNORECASE):
            return category
    return SkuType.UNKNOWN


def resolve_asset_sku(
    *,
    shadow_sold_as: str | None,
    entitlement_sold_as: str | None,
    asset_sku: str | None,
) -> str | None:
    """Select the Classic app SKU from lookup results for one robot.

    Pass None for unavailable results. The entitlement must be the robot's
    matching one-time ODOA Lite entitlement. The raw hardware SKU is a separate value.
    """
    if shadow_sold_as is not None:
        return shadow_sold_as
    if entitlement_sold_as is not None:
        return entitlement_sold_as
    return asset_sku


def is_china_sku(sku: str) -> bool:
    """Return the Classic app's regional SKU predicate, independent of model family."""
    return re.fullmatch(r"[a-zA-Z][0-9]{4}8.*", sku) is not None


def is_japan_sku(sku: str) -> bool:
    """Return the Classic app's Japan-market SKU predicate."""
    return re.fullmatch(r"[a-zA-Z][0-9]{4}6.*", sku) is not None
