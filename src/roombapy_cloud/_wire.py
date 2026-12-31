"""Classic boolean and numeric switches."""


def numeric_flag(value: bool | int | float | None) -> bool | None:
    return bool(value) if isinstance(value, (int, float)) else None
