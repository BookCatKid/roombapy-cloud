"""Classic app installation certificate registration."""

import json
from base64 import b64encode
from collections.abc import Mapping
from typing import cast

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ._http import gateway_url, send
from .discovery import AppServices
from .exceptions import CloudResponseError, RoombaCloudServiceError
from .login import GigyaIdentity

_ALGORITHM_INFO = "MA0GCSqGSIb3DQEBCwUA"
_SIGNED_PARAMETERS = ("AppId", "userId", "epoch", "key")
_REPLY_KEYS = ("userId", "AppId")
_CLOUD_ACCOUNT_NAMES = {
    "prod": "Production",
    "prod-cn": "Production CN",
    "int-test": "int-test",
    "test-qual.test": "test-qual",
}


def cloud_account_name(environment: str) -> str:
    """Map the app's service environment to the CCA cloudEnv value."""
    if environment in _CLOUD_ACCOUNT_NAMES:
        return _CLOUD_ACCOUNT_NAMES[environment]
    if environment.startswith("eng-sand-") and environment.endswith(".test"):
        number = environment.removeprefix("eng-sand-").removesuffix(".test")
        if (
            len(number) == 2
            and number.isascii()
            and number.isdecimal()
            and 1 <= int(number) <= 29
        ):
            return f"eng-sbx-{number}"
    return "Unknown"


def build_app_certificate_request(
    *,
    app_id: str,
    identity: GigyaIdentity,
    private_key: rsa.RSAPrivateKey,
    environment: str,
    datacenter_domain: str,
) -> dict[str, object]:
    """Build the Classic /CreateAppCertificate JSON request body."""
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_key_text = b64encode(public_key).decode("ascii")
    parameters = [
        {"token": "AppId", "value": app_id},
        {"token": "userId", "value": identity.uid},
        {"token": "epoch", "value": "1"},
        {"token": "key", "value": public_key_text},
    ]
    signed = "".join(item["token"] + item["value"] for item in parameters)
    signature = private_key.sign(
        signed.encode("utf-8"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return {
        "certification": {
            "parameters": parameters,
            "algorithmInfo": _ALGORITHM_INFO,
            "signedParameters": list(_SIGNED_PARAMETERS),
            "signature": b64encode(signature).decode("ascii"),
            "replyKeys": list(_REPLY_KEYS),
        },
        "cloudEnv": cloud_account_name(environment),
        "gigya": {
            "uid": identity.uid,
            "signature": identity.signature,
            "timestamp": str(identity.timestamp),
            "dc": datacenter_domain,
        },
    }


def parse_app_certificate_response(
    record: Mapping[str, object],
) -> str:
    """Read the Classic CCACertificateReply JSON certification field."""
    parameters = record["parameters"]
    if not isinstance(parameters, list):
        raise TypeError("Expected an application certificate parameter list")
    certification = record["certification"]
    if type(certification) is not str or not certification:
        raise ValueError("Missing application certificate")
    return certification


async def request_app_certificate(
    http: httpx.AsyncClient,
    *,
    services: AppServices,
    app_id: str,
    country_code: str,
    private_key: rsa.RSAPrivateKey,
    identity: GigyaIdentity,
) -> str:
    """Register the app installation's public key and return its certificate.

    The caller owns the RSA key, installation ID and returned certificate.
    This is an account-level write and is not persisted by the library.
    """
    deployment = services.deployments[services.current_deployment]
    base = deployment.secure_certificate_base
    if not base:
        raise RoombaCloudServiceError(
            "No certificate service for this deployment"
        )
    datacenter = (
        services.identity.datacenter_domain
        if services.identity is not None
        else "us1.gigya.com"
    )
    environment = "prod-cn" if country_code == "CN" else "prod"
    payload = build_app_certificate_request(
        app_id=app_id,
        identity=identity,
        private_key=private_key,
        environment=environment,
        datacenter_domain=datacenter,
    )
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = httpx.Request(
        "POST",
        gateway_url(base, "CreateAppCertificate"),
        content=body,
        headers={
            "Accept": "application/json;",
            "Content-Type": "application/json;",
        },
    )
    response = await send(http, request)
    if not response.is_success:
        raise CloudResponseError(response.status_code)
    try:
        record = cast("object", response.json())
    except ValueError:
        raise RoombaCloudServiceError(
            "Invalid application certificate response"
        ) from None
    if not isinstance(record, dict):
        raise RoombaCloudServiceError(
            "Invalid application certificate response"
        )
    try:
        return parse_app_certificate_response(
            cast("Mapping[str, object]", record)
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RoombaCloudServiceError(
            "Invalid application certificate response"
        ) from exc
