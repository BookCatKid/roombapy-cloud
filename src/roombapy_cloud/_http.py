"""Shared Classic HTTP boundaries."""

from urllib.parse import quote

import httpx2

from .exceptions import (
    CloudResponseError,
    RoombaCloudAuthError,
    RoombaCloudConnectionError,
)


async def send(
    http: httpx2.AsyncClient, request: httpx2.Request
) -> httpx2.Response:
    """Send a standalone request without inheriting cookies or following redirects."""
    try:
        return await http.send(request, auth=None, follow_redirects=False)
    except httpx2.TransportError as exc:
        raise RoombaCloudConnectionError(
            "Classic HTTP request failed"
        ) from exc


def gateway_error(
    response: httpx2.Response,
) -> CloudResponseError | RoombaCloudAuthError:
    """Classify a gateway rejection without exposing identifiers or bodies."""
    status = response.status_code
    if status < 400:
        return CloudResponseError(status)
    if status == 400 and (
        "Robot not associated with cognito user" in response.reason_phrase
    ):
        return CloudResponseError(
            status, reason="Robot is not associated with this account"
        )
    try:
        rejection = status, response.json()
    except ValueError:
        rejection = status, None
    match rejection:
        case (401, _) | (_, {"errorType": "AspenError.AuthenticationFailed"}):
            return RoombaCloudAuthError(
                "Classic session rejected", status_code=status
            )
        case _, {"errorType": "AspenError.RobotNotFound"}:
            return CloudResponseError(status, reason="Robot not found")
        case 400, {
            "errorType": "AspenError.InvalidEvent",
            "errorMessage": str(message),
        } if message.startswith("Robot ") and message.endswith(
            " does not support smart clean"
        ):
            return CloudResponseError(
                status, reason="Robot does not support Smart Clean"
            )
        case _:
            return CloudResponseError(status)


async def public_get(http: httpx2.AsyncClient, url: str) -> httpx2.Response:
    """Request public Classic content without gateway headers, cookies or auth."""
    response = await send(http, httpx2.Request("GET", url))
    if response.status_code != 200:
        raise CloudResponseError(response.status_code)
    return response


def robot_path_segment(robot_id: str) -> str:
    if not robot_id or robot_id in (".", ".."):
        raise ValueError("Expected a robot ID")
    return quote(robot_id, safe="")


def gateway_url(gateway: str, path: str) -> str:
    """Append a Classic service path to a trusted HTTPS gateway."""
    base = httpx2.URL(gateway)
    if (
        base.scheme != "https"
        or not base.host
        or base.userinfo
        or base.query
        or base.fragment
    ):
        raise ValueError("Invalid Classic gateway URL")
    return f"{str(base).rstrip('/')}/{path}"
