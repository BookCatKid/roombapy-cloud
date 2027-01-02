"""Synthetic Android 7.18.0 account and gateway exchanges."""

import json
import unittest
from unittest.mock import AsyncMock

import httpx2

from roombapy_cloud import (
    AppInfo,
    CloudResponseError,
    GigyaIdentity,
    RoombaCloudAuthError,
    RoombaCloudClient,
    RoombaCloudConnectionError,
)
from roombapy_cloud._broker import authorizations
from roombapy_cloud.discovery import IdentityService
from roombapy_cloud.maintenance import MaintenanceThreshold, PartUnit
from tests.fixtures import MISSION

APP = AppInfo("test-install", "test-version", "en", "test-device")


def discovery():
    return httpx2.Response(
        200,
        json={
            "current_deployment": "main",
            "deployments": {
                "main": {
                    "httpBase": "https://public.example/stage",
                    "awsRegion": "us-east-1",
                },
                "other": {"httpBaseAuth": "https://private.example/stage"},
            },
        },
    )


def account():
    return httpx2.Response(
        200,
        json={
            "robots": {
                "robot": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "other",
                    "cap": {},
                }
            },
            "app_cert": "test-certificate",
            "credentials": {
                "AccessKeyId": "synthetic",
                "SecretKey": "test-only",
                "SessionToken": "test-session",
                "CognitoId": "test-identity",
                "Expiration": "2099-01-01T00:00:00+0000",
            },
        },
    )


class SignIn(unittest.IsolatedAsyncioTestCase):
    def test_account_and_broker_reprs_exclude_credentials(self) -> None:
        group = authorizations(
            [
                {
                    "client_id": "installation",
                    "iot_authorizer_name": "demo",
                    "iot_signature": "test-signature",
                    "iot_token": "test-token",
                    "devices": ["downstairs"],
                    "expires": 2147483647,
                }
            ]
        )["downstairs"]
        service = IdentityService("test-key", "example.org")
        identity = GigyaIdentity("test-user", "test-signature", 1)
        text = repr((group, service, identity))
        self.assertIn("downstairs", text)
        self.assertIn("example.org", text)
        self.assertIn("test-user", text)
        self.assertNotIn("test-signature", text)
        self.assertNotIn("test-token", text)
        self.assertNotIn("test-key", text)

    async def test_discover_login_read_and_renew(self):
        identities = AsyncMock(
            side_effect=[
                GigyaIdentity.from_account_info(
                    {
                        "UID": "test-user",
                        "UIDSignature": "first",
                        "signatureTimestamp": 1,
                    }
                ),
                GigyaIdentity("test-user", "second", 2),
            ]
        )
        exchanges: list[tuple[str, str]] = []

        def server(request: httpx2.Request) -> httpx2.Response:
            exchanges.append((request.method, request.url.host))
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return discovery()
            if request.url.host == "public.example":
                self.assertEqual(request.url.path, "/stage/v2/login")
                self.assertNotIn("authorization", request.headers)
                self.assertNotIn("cookie", request.headers)
                first = len(exchanges) == 2
                self.assertEqual(
                    json.loads(request.content),
                    {
                        "app_id": "test-install",
                        "app_info": {
                            "version": "test-version",
                            "language": "en",
                            "device_name": "test-device",
                        },
                        "gigya": {
                            "uid": "test-user",
                            "signature": "first" if first else "second",
                            "timestamp": "1" if first else "2",
                        },
                        "push_info": {},
                        "assume_robot_ownership": "0",
                        "skip_ownership_check": "0",
                        "multiple_authorizer_token_support": True,
                        "authorizer_params": {"devices_per_token": 5},
                    },
                )
                return account()
            self.assertEqual(request.url.host, "private.example")
            self.assertEqual(request.url.params["app_id"], "test-install")
            self.assertIn("AWS4-HMAC-SHA256", request.headers["authorization"])
            if len(exchanges) == 3:
                return httpx2.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            return httpx2.Response(
                200,
                json=[{**MISSION, "nMssn": 3, "startTime": 1, "done": "ok"}],
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(server),
            headers={"Authorization": "unused"},
            cookies={"session": "unused"},
        ) as http:
            async with RoombaCloudClient(
                http=http, country_code="GB", app=APP, get_identity=identities
            ) as cloud:
                (robot,) = await cloud.robots()
                self.assertEqual(cloud.app_certificate, "test-certificate")
                with self.assertRaises(RoombaCloudAuthError):
                    await cloud.mission_history(robot)
                (mission,) = await cloud.mission_history(robot)
                self.assertEqual(
                    (mission.robot_id, mission.number), ("robot", 3)
                )
            self.assertFalse(http.is_closed)
            with self.assertRaisesRegex(RoombaCloudConnectionError, "closed"):
                await cloud.robots()
        self.assertEqual(
            exchanges,
            [
                ("GET", "disc-prod.iot.irobotapi.com"),
                ("POST", "public.example"),
                ("GET", "private.example"),
                ("POST", "public.example"),
                ("GET", "private.example"),
            ],
        )

    async def test_legacy_thresholds_use_app_locale_and_sku_without_account_headers(
        self,
    ):
        def server(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return discovery()
            if request.url.host == "public.example":
                return account()
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url),
                "https://content-prod.iot.irobotapi.com/v1/app/parts/en/GB/i710020",
            )
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("x-amz-security-token", request.headers)
            return httpx2.Response(
                200,
                json={
                    "maintenance": [
                        {
                            "categoryId": "bin",
                            "threshold": 2,
                            "thresholdUnit": "Runtime",
                            "guideUrl": "",
                            "parts": [],
                        },
                        {
                            "categoryId": "core",
                            "threshold": 6000,
                            "thresholdUnit": "Distance",
                            "guideUrl": "",
                            "parts": [],
                        },
                    ]
                },
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(server),
            headers={"Authorization": "unused"},
            cookies={"session": "unused"},
        ) as http:
            async with RoombaCloudClient(
                http=http,
                country_code="gb",
                app=APP,
                get_identity=AsyncMock(
                    return_value=GigyaIdentity("test-user", "signed", 1)
                ),
            ) as cloud:
                (robot,) = await cloud.robots()
                self.assertEqual(
                    await cloud.maintenance_thresholds(robot),
                    [
                        MaintenanceThreshold("bin", PartUnit.MINUTES, 120),
                        MaintenanceThreshold("core", PartUnit.FEET, 6000),
                    ],
                )
            self.assertFalse(http.is_closed)

    async def test_notifications_use_signed_robot_gateway_and_app_version(
        self,
    ):
        def server(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return discovery()
            if request.url.host == "public.example":
                return account()
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url),
                "https://private.example/stage/v1/robots/robot/timeline?event_type=HKC&details_type_filter=all&app_version=test-version&limit=50",
            )
            self.assertIn("AWS4-HMAC-SHA256", request.headers["authorization"])
            return httpx2.Response(200, json={"events": []})

        async with (
            httpx2.AsyncClient(transport=httpx2.MockTransport(server)) as http,
            RoombaCloudClient(
                http=http,
                country_code="GB",
                app=APP,
                get_identity=AsyncMock(
                    return_value=GigyaIdentity("test-user", "signed", 1)
                ),
            ) as cloud,
        ):
            (robot,) = await cloud.robots()
            self.assertEqual(await cloud.notifications(robot), [])

    async def test_service_default_history_uses_signed_robot_gateway(self):
        def server(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return discovery()
            if request.url.host == "public.example":
                return account()
            self.assertEqual(request.url.host, "private.example")
            self.assertEqual(
                request.url.path, "/stage/v1/robot/missionhistory"
            )
            self.assertIn("AWS4-HMAC-SHA256", request.headers["authorization"])
            self.assertEqual(request.url.params["app_id"], APP.app_id)
            self.assertNotIn("maxReports", request.url.params)
            self.assertNotIn("maxAge", request.url.params)
            return httpx2.Response(200, json=[])

        async with (
            httpx2.AsyncClient(transport=httpx2.MockTransport(server)) as http,
            RoombaCloudClient(
                http=http,
                country_code="GB",
                app=APP,
                get_identity=AsyncMock(
                    return_value=GigyaIdentity("test-user", "signed", 1)
                ),
            ) as cloud,
        ):
            (robot,) = await cloud.robots()
            self.assertEqual(
                await cloud.mission_history(robot, limit="app_default"), []
            )

    async def test_login_rejection_is_private_and_not_replayed(self):
        def server(request: httpx2.Request) -> httpx2.Response:
            if request.method == "GET":
                return discovery()
            return httpx2.Response(
                302,
                headers={"Location": "https://other.example/"},
                text="private detail",
            )

        identity = GigyaIdentity("test-user", "private detail", 1)
        self.assertNotIn("private detail", repr(identity))
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(server), follow_redirects=True
        ) as http:
            with self.assertRaises(CloudResponseError) as error:
                async with RoombaCloudClient(
                    http=http,
                    country_code="US",
                    app=APP,
                    get_identity=AsyncMock(return_value=identity),
                ):
                    self.fail("Redirect must not open a session")
        self.assertEqual(error.exception.status_code, 302)
        self.assertNotIn("private detail", str(error.exception))

    async def test_insecure_gateway_rejected_before_requesting_identity(self):
        def server(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200,
                json={
                    "current_deployment": "a",
                    "deployments": {
                        "a": {"httpBase": "http://example.invalid"}
                    },
                },
            )

        get_identity = AsyncMock()
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(server)
        ) as http:
            with self.assertRaisesRegex(ValueError, "gateway"):
                async with RoombaCloudClient(
                    http=http,
                    country_code="US",
                    app=APP,
                    get_identity=get_identity,
                ):
                    self.fail("Unexpected session")
        get_identity.assert_not_awaited()

    async def test_renewal_cannot_switch_accounts(self):
        def server(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return discovery()
            if request.method == "POST":
                self.assertEqual(
                    json.loads(request.content)["gigya"]["uid"], "first"
                )
                return account()
            return httpx2.Response(
                403, json={"errorType": "AspenError.AuthenticationFailed"}
            )

        identities = AsyncMock(
            side_effect=[
                GigyaIdentity("first", "test", 1),
                GigyaIdentity("second", "test", 2),
            ]
        )
        async with (
            httpx2.AsyncClient(transport=httpx2.MockTransport(server)) as http,
            RoombaCloudClient(
                http=http, country_code="GB", app=APP, get_identity=identities
            ) as cloud,
        ):
            (robot,) = await cloud.robots()
            with self.assertRaises(RoombaCloudAuthError):
                await cloud.mission_history(robot)
            with self.assertRaisesRegex(
                RoombaCloudAuthError, "Account changed"
            ):
                await cloud.robots()
