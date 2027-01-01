"""Classic account login through an authorized Gigya identity provider."""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Self, TypedDict, cast

import httpx

from ._http import gateway_url, send
from .discovery import IdentityService
from .exceptions import (
    CloudResponseError,
    RoombaCloudAuthError,
    RoombaCloudServiceError,
)
from .session import LoginResponse


class _AccountInfo(TypedDict):
    UID: str
    UIDSignature: str
    signatureTimestamp: int | str


@dataclass(frozen=True, slots=True)
class GigyaIdentity:
    """Fresh account identity from the provider's accounts.getAccountInfo result."""

    uid: str = field(repr=False)
    signature: str = field(repr=False)
    timestamp: int

    @classmethod
    def from_account_info(cls, account: _AccountInfo) -> Self:
        """Select the identity fields from a successful Gigya SDK response."""
        timestamp = account["signatureTimestamp"]
        if (
            isinstance(timestamp, str)
            and timestamp.isascii()
            and timestamp.isdecimal()
        ):
            timestamp = int(timestamp)
        if type(timestamp) is not int:
            raise TypeError("Expected a decimal identity timestamp")
        return cls(account["UID"], account["UIDSignature"], timestamp)


@dataclass(frozen=True, slots=True)
class AppInfo:
    """The caller's app installation, shared by login and gateway reads."""

    app_id: str = field(repr=False)
    version: str
    language: str
    device_name: str = field(repr=False)
    device_id: str | None = field(default=None, repr=False)


@dataclass(slots=True)
class ClassicLogin:
    http: httpx.AsyncClient = field(repr=False)
    gateway: str = field(repr=False)
    app: AppInfo
    get_identity: Callable[[], Awaitable[GigyaIdentity]] = field(repr=False)
    _uid: str | None = field(default=None, init=False, repr=False)

    async def __call__(self) -> LoginResponse:
        url = gateway_url(self.gateway, "v2/login")
        identity = await self.get_identity()
        if not identity.uid or not identity.signature:
            raise RoombaCloudAuthError("Incomplete account identity")
        if self._uid is not None and identity.uid != self._uid:
            raise RoombaCloudAuthError(
                "Account changed during session renewal"
            )
        info = {
            "version": self.app.version,
            "language": self.app.language,
            "device_name": self.app.device_name,
        }
        if self.app.device_id:
            info["device_id"] = self.app.device_id
        request = httpx.Request(
            "POST",
            url,
            json={
                "app_id": self.app.app_id,
                "app_info": info,
                "gigya": {
                    "uid": identity.uid,
                    "signature": identity.signature,
                    "timestamp": str(identity.timestamp),
                },
                "push_info": {},
                "assume_robot_ownership": "0",
                "skip_ownership_check": "0",
                "multiple_authorizer_token_support": True,
                "authorizer_params": {"devices_per_token": 5},
            },
        )
        response = await send(self.http, request)
        if response.status_code in (401, 403):
            raise RoombaCloudAuthError(
                "Classic gateway login rejected",
                status_code=response.status_code,
            )
        if not response.is_success:
            raise CloudResponseError(response.status_code)
        try:
            result = cast("Mapping[str, object]", response.json())
        except ValueError:
            raise RoombaCloudServiceError("Invalid account response") from None
        if "credentials" not in result or "robots" not in result:
            raise RoombaCloudServiceError("Incomplete account response")
        self._uid = identity.uid
        return cast("LoginResponse", result)


async def password_identity(
    http: httpx.AsyncClient,
    service: IdentityService,
    email: str,
    password: str,
) -> GigyaIdentity:
    """Obtain a fresh signed account identity using the regional site configuration."""
    domain = service.datacenter_domain
    if (
        not re.fullmatch(r"[a-z0-9-]+[.]gigya[.]com", domain)
        or not service.api_key
    ):
        raise RoombaCloudServiceError("Invalid identity service configuration")
    request = httpx.Request(
        "POST",
        f"https://accounts.{domain}/accounts.login",
        data={
            "apiKey": service.api_key,
            "loginID": email,
            "password": password,
            "format": "json",
        },
    )
    response = await send(http, request)
    if response.status_code in (401, 403):
        raise RoombaCloudAuthError(
            "Identity provider sign-in rejected",
            status_code=response.status_code,
        )
    if not response.is_success:
        raise CloudResponseError(response.status_code)
    try:
        body = cast("Mapping[str, object]", response.json())
        code = body["errorCode"]
        if type(code) is not int:
            raise TypeError
        if code:
            raise RoombaCloudAuthError(f"Account sign-in failed (code {code})")
        identity = GigyaIdentity.from_account_info(cast("_AccountInfo", body))
    except (ValueError, KeyError, TypeError):
        raise RoombaCloudServiceError(
            "Invalid identity service response"
        ) from None
    return identity
