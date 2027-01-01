"""Classic MQTT topic components."""

from .account import AccountRobot


def validate_prefix(prefix: str) -> None:
    if not prefix or any(c in prefix for c in "+#\0"):
        raise ValueError("Invalid IoT topic prefix")


def validate_thing_name(thing_name: str) -> None:
    if not thing_name or any(c in thing_name for c in "/+#\0"):
        raise ValueError("Expected one MQTT thing name")


def thing_topic(prefix: str, thing_name: str) -> str:
    validate_thing_name(thing_name)
    return f"{prefix}/things/{thing_name}"


def shadow_route(
    robot: AccountRobot, name: str | None
) -> tuple[str, str | None]:
    return (
        robot.robot_id,
        name if robot.capabilities.supports_named_shadows else None,
    )


def shadow_topic(prefix: str, thing_name: str, name: str | None) -> str:
    shadow = thing_topic(prefix, thing_name) + "/shadow"
    if name is not None:
        shadow += f"/name/{name}"
    return shadow
