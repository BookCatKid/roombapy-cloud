"""Assertions shared by Classic fixture tests."""


def present[T](value: T | None) -> T:
    """Require a reported value, including empty collections and zero."""
    if value is None:
        raise AssertionError("Expected a reported value")
    return value
