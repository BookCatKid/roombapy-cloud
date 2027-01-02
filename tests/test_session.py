"""Synthetic Classic logins and gateway responses. No network or account needed."""

import asyncio
import hashlib
import json
import unittest
from calendar import Day
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, time
from typing import cast

import httpx2

from roombapy_cloud import (
    Cleaning,
    CloudResponseError,
    FavoriteDraft,
    RobotOwnership,
    RoombaCloudAuthError,
    ScheduledDoNotDisturb,
    ScheduledSmartClean,
    TeamingType,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.discovery import parse_app_services
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.households import parse_households
from roombapy_cloud.maintenance import PartCategory, PartHealth, PartResetBy
from roombapy_cloud.maps import MapRecord, parse_smart_maps
from roombapy_cloud.scores import CleanScoreError
from roombapy_cloud.session import AccountSession, LoginResponse
from roombapy_cloud.teaming import TeamingMission, parse_teaming_configurations
from tests.assertions import present
from tests.fixtures import MISSION, MISSION_STATUS, login_response


async def login() -> LoginResponse:
    return login_response()


async def teaming_login() -> LoginResponse:
    data = login_response()
    data["robots"]["mop"]["svcDeplId"] = "app"
    data["robots"]["vac"] = {
        "sku": "i710020",
        "password": "dummy",
        "svcDeplId": "robot",
    }
    return data


class GatewaySession(unittest.IsolatedAsyncioTestCase):
    async def client(
        self,
        login: Callable[[], Awaitable[LoginResponse]],
        handler: Callable[[httpx2.Request], httpx2.Response]
        | Callable[[httpx2.Request], Coroutine[None, None, httpx2.Response]],
        *,
        region: str = "eu-west-1",
    ) -> tuple[Gateway, AccountSession]:
        services = parse_app_services(
            {
                "current_deployment": "app",
                "deployments": {
                    "app": {
                        "awsRegion": region,
                        "httpBaseAuth": "https://account.example/api",
                    },
                    "robot": {
                        "httpBaseAuth": "https://robot.example/stage",
                        "awsRegion": "us-west-2",
                    },
                },
            }
        )
        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
        )
        session = await self.enterAsyncContext(AccountSession(login))
        client = Gateway(
            http, app_id="application", services=services, session=session
        )
        return client, session

    async def test_app_certificate_tracks_current_login(self) -> None:
        async def login_with_cert() -> LoginResponse:
            response = login_response()
            response["app_cert"] = "certificate"
            return response

        async def login_without_cert() -> LoginResponse:
            response = login_response()
            response["app_cert"] = None
            return response

        for factory, expected in (
            (login_with_cert, "certificate"),
            (login_without_cert, None),
        ):
            with self.subTest(expected=expected):
                session = await self.enterAsyncContext(AccountSession(factory))
                self.assertIsNone(session.app_certificate)
                await session.robots()
                self.assertEqual(session.app_certificate, expected)

    async def test_signed_read_uses_app_region_and_robot_endpoint(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.host, "robot.example")
            self.assertEqual(request.url.path, "/stage/v1/mop/missionhistory")
            auth = request.headers["authorization"]
            self.assertTrue(
                auth.startswith("AWS4-HMAC-SHA256 Credential=test-id-1/")
            )
            self.assertIn("/eu-west-1/execute-api/aws4_request", auth)
            self.assertIn("x-amz-content-sha256", auth)
            self.assertEqual(
                request.headers["x-amz-security-token"], "temporary-1"
            )
            return httpx2.Response(
                200, json=[{**MISSION, "nMssn": 12, "startTime": 0}]
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (mission,) = await client.mission_history(robot)
        self.assertEqual(mission.robot_id, "mop")
        self.assertNotIn("test-only", repr(session))
        await session.aclose()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await client.mission_history(robot)

    async def test_inventory_reads_ownership_only_for_current_classic_candidates(
        self,
    ) -> None:
        # Classic718 RobotOwnershipInfoDeserializer and ten-robot request batches.
        async def devices() -> LoginResponse:
            response = login_response()
            response["robots"] = {
                f"unit{n:02}": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "robot",
                }
                for n in range(11)
            }
            response["robots"]["other-app"] = {
                "sku": "i710020",
                "digiCap": {"appVer": 1},
                "password": "dummy",
            }
            return response

        batches = [
            [f"unit{n:02}" for n in range(10)],
            ["unit10"],
        ]
        requests: list[httpx2.Request] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(
                str(request.url), "https://account.example/api/v1/robots/owned"
            )
            self.assertIn("authorization", request.headers)
            batch = batches[len(requests)]
            requests.append(request)
            self.assertEqual(json.loads(request.content), {"robots": batch})
            owners = {"unit00": "UNOWNED", "unit10": "OWNED_BY_OTHER_USER"}
            return httpx2.Response(
                200,
                json={
                    key: {"owned": owners.get(key, "OWNED_BY_CALLER")}
                    for key in reversed(batch)
                },
            )

        client, _ = await self.client(devices, respond)
        original = await client.inventory()
        self.assertEqual(requests, [])
        inventory = await client.inventory(include_ownership=True)
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            [r.ownership for r in inventory.robots],
            [
                RobotOwnership.UNOWNED,
                *([RobotOwnership.CURRENT_USER] * 9),
                RobotOwnership.OTHER_USER,
            ],
        )
        self.assertTrue(all(r.ownership is None for r in original.robots))
        self.assertIsNone(original.registered_elsewhere)
        (other,) = present(inventory.registered_elsewhere)
        self.assertEqual(other.robot_id, "unit10")
        self.assertIs(inventory.without_live_authorization[-1], other)

    async def test_concurrent_renewal_survives_one_cancelled_caller(self):
        started = asyncio.Event()
        resume = asyncio.Event()
        logins = 0

        async def login() -> LoginResponse:
            nonlocal logins
            logins += 1
            if logins == 1:
                return login_response(minutes=9)
            started.set()
            await resume.wait()
            return login_response(logins)

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                request.headers["x-amz-security-token"], "temporary-2"
            )
            return httpx2.Response(200, json=[])

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        first = asyncio.create_task(client.mission_history(robot))
        await started.wait()
        others = [
            asyncio.create_task(client.mission_history(robot))
            for _ in range(2)
        ]
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        resume.set()
        self.assertEqual(await asyncio.gather(*others), [[], []])
        self.assertEqual(logins, 2)

    async def test_household_history_retains_access_diagnostics(self) -> None:
        # Classic718 onError, ApiGatewayResponse and AwsApiGatewayNetworkSession.
        logins = 0
        requests: list[tuple[str, int]] = []

        async def sign_in() -> LoginResponse:
            nonlocal logins
            logins += 1
            data = login_response(logins)
            data["robots"] = dict.fromkeys(
                ("detached", "forbidden", "missing", "mop", "vac"),
                data["robots"]["mop"],
            )
            return data

        def respond(request: httpx2.Request) -> httpx2.Response:
            robot = request.url.path.split("/")[-2]
            requests.append((robot, logins))
            match robot:
                case "detached":
                    return httpx2.Response(
                        400,
                        extensions={
                            "reason_phrase": (
                                b"Robot not associated with cognito user private"
                            )
                        },
                    )
                case "forbidden":
                    return httpx2.Response(403)
                case "missing":
                    return httpx2.Response(
                        404, json={"errorType": "AspenError.RobotNotFound"}
                    )
                case "mop":
                    return httpx2.Response(401)
                case _:
                    return httpx2.Response(200, json=[MISSION])

        client, _ = await self.client(sign_in, respond)
        history = await client.household_history()
        (entry,) = history.missions
        self.assertEqual(entry.robot.robot_id, "vac")
        self.assertEqual(entry.mission.number, 1901)
        detached, forbidden, missing, unauthorized = history.failures
        self.assertIn("not associated with this account", str(detached.error))
        self.assertNotIn("private", repr(history))
        self.assertIsInstance(forbidden.error, CloudResponseError)
        self.assertIn("HTTP 403", str(forbidden.error))
        self.assertIn("Robot not found", str(missing.error))
        self.assertIsInstance(unauthorized.error, RoombaCloudAuthError)
        self.assertIn("HTTP 401", str(unauthorized.error))
        self.assertEqual(
            requests,
            [
                ("detached", 1),
                ("forbidden", 1),
                ("missing", 1),
                ("mop", 1),
                ("vac", 2),
            ],
        )

    async def test_authentication_failure_invalidates_without_replay(self):
        logins = 0
        requests: list[str] = []

        async def login() -> LoginResponse:
            nonlocal logins
            logins += 1
            return login_response(logins)

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(request.headers["x-amz-security-token"])
            if len(requests) == 1:
                return httpx2.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            return httpx2.Response(200, json=[])

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        with self.assertRaises(RoombaCloudAuthError):
            await client.mission_history(robot)
        self.assertEqual(requests, ["temporary-1"])
        await client.mission_history(robot)
        self.assertEqual(requests, ["temporary-1", "temporary-2"])

    async def test_expired_login_and_failed_refresh_can_recover(self):
        responses = iter(
            (
                login_response(minutes=-1),
                login_response(minutes=9),
                None,
                login_response(),
            )
        )

        async def login() -> LoginResponse:
            result = next(responses)
            if result is None:
                raise ConnectionError("offline")
            return result

        async with AccountSession(login) as session:
            with self.assertRaisesRegex(RoombaCloudAuthError, "expired"):
                await session.robots()
            await session.robots()
            with self.assertRaises(ConnectionError):
                await session.robots()
            (robot,) = await session.robots()
            self.assertEqual(robot.robot_id, "mop")

    async def test_close_awaits_login_cleanup(self):
        started = asyncio.Event()
        finished = asyncio.Event()

        async def login() -> LoginResponse:
            try:
                started.set()
                return await asyncio.Future[LoginResponse]()
            finally:
                finished.set()

        session = AccountSession(login)
        read = asyncio.create_task(session.robots())
        await started.wait()
        await session.aclose()
        self.assertTrue(finished.is_set())
        with self.assertRaises(asyncio.CancelledError):
            await read

    async def test_removed_robot_is_not_queried_after_renewal(self):
        renewed = login_response(2)
        renewed["robots"].clear()
        responses = iter((login_response(minutes=9), renewed))

        async def login() -> LoginResponse:
            return next(responses)

        def unexpected(_request: httpx2.Request) -> httpx2.Response:
            self.fail("Removed robot sent a gateway request")

        client, session = await self.client(login, unexpected)
        (robot,) = await session.robots()
        with self.assertRaisesRegex(ValueError, "absent"):
            await client.mission_history(robot)
        self.assertEqual(await session.robots(), ())

    async def test_late_failure_does_not_invalidate_newer_login(self):
        started = asyncio.Event()
        finish = asyncio.Event()
        logins = 0

        async def login() -> LoginResponse:
            nonlocal logins
            logins += 1
            return login_response(logins)

        async def respond(request: httpx2.Request) -> httpx2.Response:
            if request.headers["x-amz-security-token"] == "temporary-1":
                if not started.is_set():
                    started.set()
                    await finish.wait()
                return httpx2.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            self.assertIn(
                "/us-east-1/execute-api/", request.headers["authorization"]
            )
            return httpx2.Response(200, json=[])

        client, session = await self.client(login, respond, region="")
        (robot,) = await session.robots()
        late = asyncio.create_task(client.mission_history(robot))
        await started.wait()
        with self.assertRaises(RoombaCloudAuthError):
            await client.mission_history(robot)
        await client.mission_history(robot)
        finish.set()
        with self.assertRaises(RoombaCloudAuthError):
            await late
        await client.mission_history(robot)
        self.assertEqual(logins, 2)

    async def test_recurring_teaming_writes_check_both_robots_and_read_gateway_state(
        self,
    ):
        requests: list[httpx2.Request] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/vac/team/config/enable",
            )
            self.assertIn(
                "/eu-west-1/execute-api/", request.headers["authorization"]
            )
            self.assertEqual(
                request.headers["x-amz-content-sha256"],
                hashlib.sha256(request.content).hexdigest(),
            )
            return httpx2.Response(
                200,
                json={
                    "teaming": {
                        "primary": [
                            {
                                "secondary_robot_id": "mop",
                                "teaming_type": "everytime",
                                "teaming_enable": "false",
                                "everytime_data": {
                                    "cmd": {"command": "start"}
                                },
                            }
                        ]
                    }
                },
            )

        client, session = await self.client(teaming_login, respond)
        mop, vac = await session.robots()
        for enabled in (True, False):
            (action,) = await client.set_recurring_teaming_enabled(
                vac, mop, enabled=enabled
            )
            self.assertIs(action.enabled, False)
            self.assertEqual(action.primary_robot_id, "vac")
            self.assertEqual(action.secondary_robot_id, "mop")
            self.assertEqual(
                json.loads(requests[-1].content),
                {
                    "primary_robot_id": "vac",
                    "secondary_robot_id": "mop",
                    "teaming_type": "everytime",
                    "enable": enabled,
                },
            )
        (unknown,) = read_inventory(
            {
                "robots": {
                    "absent": {
                        "sku": "m610020",
                        "password": "dummy",
                        "svcDeplId": "robot",
                    }
                }
            }
        ).robots
        for first, second in ((vac, unknown), (unknown, mop)):
            with self.assertRaisesRegex(ValueError, "absent"):
                await client.set_recurring_teaming_enabled(
                    first, second, enabled=True
                )
        with self.assertRaisesRegex(ValueError, "team ID"):
            await client.cancel_teaming(vac, mop, action)
        self.assertEqual(len(requests), 2)

    async def test_teaming_cancellation_and_removal_have_different_scope(self):
        requests: list[tuple[str, object]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "robot.example")
            requests.append(
                (request.url.path, cast("object", json.loads(request.content)))
            )
            return httpx2.Response(204)

        client, session = await self.client(teaming_login, respond)
        mop, vac = await session.robots()
        (action,) = parse_teaming_configurations(
            {
                "teaming": {
                    "secondary": [
                        {
                            "primary_robot_id": "vac",
                            "teaming_type": "scheduled",
                            "scheduled_data": {
                                "schedule": [
                                    {
                                        "team_id": "one",
                                        "cmd": {"command": "start"},
                                    }
                                ]
                            },
                        }
                    ]
                }
            },
            robot_id="mop",
        )
        with self.assertRaises(ValueError):
            await client.cancel_teaming(mop, vac, action)
        with self.assertRaises(ValueError):
            await client.delete_teaming(vac, mop, kind=TeamingType.SCHEDULED)
        with self.assertRaises(ValueError):
            await client.delete_teaming(vac, vac, kind=TeamingType.ONE_TIME)
        await client.cancel_teaming(vac, mop, action)
        await client.delete_teaming(vac, mop, kind=TeamingType.EVERY_TIME)
        await client.delete_teaming(vac, mop, kind=TeamingType.ONE_TIME)
        self.assertEqual(
            requests,
            [
                (
                    "/stage/v1/vac/team/cancel",
                    {
                        "team_id": "one",
                        "secondary_robot_id": "mop",
                        "teaming_type": "scheduled",
                    },
                ),
                (
                    "/stage/v1/vac/team/delete",
                    {"secondary_robot_id": "mop", "teaming_type": "everytime"},
                ),
                (
                    "/stage/v1/vac/team/delete",
                    {"secondary_robot_id": "mop", "teaming_type": "onetime"},
                ),
            ],
        )

    async def test_failed_teaming_change_is_not_replayed(self):
        requests: list[httpx2.Request] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            return httpx2.Response(503)

        client, session = await self.client(teaming_login, respond)
        mop, vac = await session.robots()
        with self.assertRaises(CloudResponseError):
            await client.set_recurring_teaming_enabled(vac, mop, enabled=False)
        self.assertEqual(len(requests), 1)

    async def test_team_status_uses_the_requested_robots_signed_deployment(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/vac/team/status",
            )
            self.assertIn(
                "/eu-west-1/execute-api/", request.headers["authorization"]
            )
            return httpx2.Response(
                200,
                json={
                    "shadow": {
                        "timestamp": 5,
                        "state": {
                            "reported": {
                                "cleanMissionStatus": {
                                    **MISSION_STATUS,
                                    "cycle": "clean",
                                    "notReady": 0,
                                }
                            },
                            "desired": {
                                "cleanMissionStatus": {
                                    **MISSION_STATUS,
                                    "cycle": "none",
                                    "notReady": 0,
                                }
                            },
                        },
                    }
                },
            )

        client, session = await self.client(teaming_login, respond)
        mop, vacuum = await session.robots()
        self.assertNotEqual(mop.deployment_id, vacuum.deployment_id)
        shadow = await client.teaming_shadow(vacuum)
        self.assertEqual(shadow.robot_id, vacuum.robot_id)
        mission = shadow.current_state.mission
        if mission is None:
            self.fail("Missing primary mission status")
        self.assertIs(mission.ready_as_team_primary, False)
        self.assertIsNone(shadow.connectivity.connected)

    async def test_team_reports_use_the_signed_robot_gateway(self) -> None:
        team = 0

        async def current_login() -> LoginResponse:
            data = login_response()
            data["robots"]["mop"]["cap"] = {"team": team}
            return data

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            if request.url.path == "/stage/v1/mop/missionhistory":
                return httpx2.Response(
                    200, json=[{**MISSION, "nMssn": 3, "startTime": 0}]
                )
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/mop/team/report",
            )
            self.assertIn(
                "/eu-west-1/execute-api/", request.headers["authorization"]
            )
            return httpx2.Response(
                200,
                json={
                    "report": [
                        {
                            "team_id": "pair",
                            "teaming_state": "InProgress:SecondaryRunning",
                            "primary_robot_id": "vacuum",
                            "primary_nMssn": 18,
                            "secondary_robot_id": "mop",
                            "secondary_nMssn": 3,
                        }
                    ]
                },
            )

        client, session = await self.client(current_login, respond)
        (robot,) = await session.robots()
        team = 1
        _ = await session.robots(refresh=True)
        (report,) = await client.teaming_reports(robot)
        self.assertEqual(report.primary.number, 18)
        self.assertEqual(report.secondary, TeamingMission(robot.robot_id, 3))
        self.assertEqual(report.details, ("SecondaryRunning",))
        (mission,) = await client.mission_history(
            robot, teaming_reports=[report]
        )
        self.assertEqual(mission.teaming_reports, (report,))

    async def test_team_history_uses_each_robots_own_deployment(self):
        requests: list[tuple[str, str]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            requests.append((request.url.host, request.url.path))
            if request.url.path.endswith("/team/report"):
                return httpx2.Response(
                    200,
                    json={
                        "report": [
                            {
                                "team_id": "pair",
                                "teaming_state": "Success",
                                "primary_robot_id": "vac",
                                "primary_nMssn": 0,
                                "secondary_robot_id": "mop",
                                "secondary_nMssn": 0,
                            }
                        ]
                    },
                )
            self.assertEqual(request.url.params["maxAge"], "365")
            minutes = 12 if request.url.host == "robot.example" else 5
            return httpx2.Response(
                200,
                json=[
                    {**MISSION, "nMssn": 0, "startTime": 1, "runM": minutes}
                ],
            )

        client, session = await self.client(teaming_login, respond)
        mop, vacuum = await session.robots()
        (run,) = await client.team_history(vacuum, limit="past_year")
        self.assertEqual(run.mop, mop)
        self.assertEqual(run.cleaning_minutes, 17)
        self.assertCountEqual(
            requests,
            [
                ("robot.example", "/stage/v1/vac/team/report"),
                ("robot.example", "/stage/v1/vac/missionhistory"),
                ("account.example", "/api/v1/mop/missionhistory"),
            ],
        )

    async def test_disabled_teaming_prevents_report_requests(self):
        async def login() -> LoginResponse:
            data = login_response()
            data["robots"]["mop"]["cap"] = {"team": 0}
            return data

        def respond(_request: httpx2.Request) -> httpx2.Response:
            self.fail("Unexpected gateway request")

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        with self.assertRaisesRegex(ValueError, "teaming"):
            await client.teaming_reports(robot)

    async def test_teaming_read_uses_signed_robot_gateway(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url), "https://robot.example/stage/v1/mop/team"
            )
            self.assertIn(
                "/eu-west-1/execute-api/", request.headers["authorization"]
            )
            return httpx2.Response(
                200,
                json={
                    "teaming": {
                        "secondary": [
                            {
                                "primary_robot_id": "vacuum",
                                "teaming_type": "onetime",
                                "onetime_data": {
                                    "team_id": "example",
                                    "cmd": {"command": "start"},
                                },
                            }
                        ]
                    }
                },
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (team,) = await client.teaming_configurations(robot)
        self.assertEqual(team.primary_robot_id, "vacuum")
        self.assertEqual(team.secondary_robot_id, robot.robot_id)

    async def test_time_estimates_use_the_signed_robot_gateway(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/robots/mop/time-estimates",
            )
            self.assertIn("AWS4-HMAC-SHA256", request.headers["authorization"])
            return httpx2.Response(
                200,
                json={
                    "robot_id": "mop",
                    "time_estimates": [
                        {
                            "estimate": 90,
                            "unit": "seconds",
                            "confidence": "GOOD_CONFIDENCE",
                        }
                    ],
                },
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (estimate,) = await client.time_estimates(robot)
        self.assertEqual((estimate.robot_id, estimate.minutes), ("mop", 2))

    async def test_map_and_part_reads_use_the_robot_gateway(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "robot.example")
            self.assertIn("AWS4-HMAC-SHA256", request.headers["authorization"])
            if (
                request.url.raw_path
                == b"/stage/v1/mop/pmaps?visible=true&activeDetails=2"
            ):
                return httpx2.Response(
                    200, json=[{"pmap_id": "floor", "active_pmapv_id": "1"}]
                )
            self.assertEqual(
                request.url.raw_path, b"/stage/v1/robots/mop/parts"
            )
            return httpx2.Response(
                200,
                json={
                    "parts": [
                        {
                            "part_id": "pad",
                            "counter": 7,
                            "counter_category": "replacement",
                            "count_type": "pad_washes_used",
                            "count_used": 3,
                            "reset_by": "user",
                        }
                    ]
                },
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (floor,) = await client.smart_maps(robot)
        self.assertEqual(floor.version.map_id, "floor")
        self.assertEqual(floor.requested_robot_id, "mop")
        (pad,) = await client.part_life(robot)
        self.assertEqual(pad.robot_id, "mop")
        self.assertEqual(pad.used, 3)
        self.assertIs(pad.reset_by, PartResetBy.USER)
        self.assertIs(pad.category, PartCategory.REPLACEMENT)
        self.assertIs(pad.health, PartHealth.EXCELLENT)
        self.assertFalse(pad.is_critical)

    async def test_reset_signs_exact_body_and_requires_a_new_report(self):
        requests: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(request.method)
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/robots/mop/parts",
            )
            if request.method == "POST":
                self.assertEqual(
                    json.loads(request.content),
                    {"parts": [{"part_id": "pad", "counter": 0}]},
                )
                self.assertEqual(
                    request.headers["x-amz-content-sha256"],
                    hashlib.sha256(request.content).hexdigest(),
                )
                self.assertIn(
                    "x-amz-content-sha256", request.headers["authorization"]
                )
                self.assertIn(
                    "/eu-west-1/execute-api/", request.headers["authorization"]
                )
                return httpx2.Response(204)
            return httpx2.Response(
                200,
                json={
                    "parts": [
                        {
                            "part_id": "pad",
                            "counter": 81 if len(requests) == 1 else 0,
                            "count_type": "pad_washes_used",
                            "reset_by": "user",
                        }
                    ]
                },
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (before,) = await client.part_life(robot)
        await client.reset_part(robot, before)
        self.assertEqual(requests, ["GET", "POST"])
        (after,) = await client.part_life(robot)
        self.assertEqual(before.counter, 81)
        self.assertEqual(after.counter, 0)
        self.assertIs(after.health, PartHealth.EXCELLENT)

    async def test_failed_reset_is_not_replayed_after_authentication_renewal(
        self,
    ):
        attempts: list[str] = []
        logins = 0

        async def login() -> LoginResponse:
            nonlocal logins
            logins += 1
            return login_response(logins)

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.method == "POST":
                attempts.append(request.headers["x-amz-security-token"])
                return httpx2.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            return httpx2.Response(
                200,
                json={
                    "parts": [
                        {
                            "part_id": "pad",
                            "counter": 75,
                            "count_type": "missions",
                        }
                    ]
                },
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        (part,) = await client.part_life(robot)
        self.assertTrue(part.user_resettable)
        with self.assertRaises(RoombaCloudAuthError):
            await client.reset_part(robot, part)
        self.assertEqual(logins, 1)
        await client.part_life(robot)
        self.assertEqual(logins, 2)
        self.assertEqual(attempts, ["temporary-1"])

    async def test_favorite_writes_use_account_gateway_and_check_every_robot(
        self,
    ):
        methods: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            methods.append(request.method)
            self.assertEqual(request.url.host, "account.example")
            self.assertIn(
                "/eu-west-1/execute-api/", request.headers["authorization"]
            )
            if request.method == "GET":
                return httpx2.Response(
                    200, json=[{"favorite_id": "routine", "name": "Morning"}]
                )
            self.assertEqual(
                request.headers["x-amz-content-sha256"],
                hashlib.sha256(request.content).hexdigest(),
            )
            if request.method == "DELETE":
                self.assertEqual(request.url.path.split("/")[-1], "routine")
                self.assertEqual(request.content, b"")
                return httpx2.Response(204)
            self.assertEqual(
                json.loads(request.content)["commanddefs"][0]["robot_id"],
                "mop",
            )
            return httpx2.Response(200, json={"favorite_id": "routine"})

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        draft = FavoriteDraft(
            name="Morning",
            color="#123456",
            display_order=1,
            cleanings=(Cleaning(robot=robot),),
        )
        self.assertEqual(await client.create_favorite(draft), "routine")
        (existing,) = await client.favorites()
        await client.replace_favorite(existing, draft)
        (other,) = read_inventory(
            {"robots": {"outside": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        foreign = FavoriteDraft(
            name="Evening",
            color="#123456",
            display_order=2,
            cleanings=(*draft.cleanings, Cleaning(robot=other)),
        )
        with self.assertRaisesRegex(ValueError, "absent"):
            await client.create_favorite(foreign)
        await client.delete_favorite(existing)
        self.assertEqual(methods, ["POST", "GET", "PUT", "DELETE"])

    async def test_signed_quiet_period_lifecycle_preserves_robot_assignments(
        self,
    ):
        (home,) = parse_households(
            [
                {
                    "household_id": "home/a",
                    "household_name": "Home",
                    "household_robots": [
                        {"robot_id": "vac"},
                        {"robot_id": "mop"},
                    ],
                }
            ]
        )
        night = ScheduledDoNotDisturb(
            name="Night",
            days=frozenset({Day.SATURDAY, Day.FRIDAY}),
            local_time=time(22, 30),
            end_time=time(7),
            enabled=True,
            repeats_weekly=True,
        )
        nap = ScheduledDoNotDisturb(
            name="Nap",
            days=frozenset({Day.SUNDAY}),
            local_time=time(12),
            end_time=time(13, 15),
            enabled=False,
            repeats_weekly=False,
        )
        options = {
            "name": "Night",
            "frequency": "WEEKLY",
            "enabled": True,
            "start": {"hour": 22, "min": 30, "day": [5, 6]},
            "end": {"hour": 7, "min": 0, "day": [6, 0]},
            "commands": [
                {"command": {"command": "start_dnd"}},
                {"command": {"command": "pause"}},
                {"command": {"command": "dock"}},
            ],
            "end_commands": [{"command": {"command": "stop_dnd"}}],
        }
        updated = {
            **options,
            "name": "Nap",
            "frequency": "ONCE",
            "enabled": False,
            "start": {"hour": 12, "min": 0, "day": [0]},
            "end": {"hour": 13, "min": 15, "day": [0]},
        }
        group = {
            "household_schedule_id": "quiet/one",
            "schedules": [
                {
                    "schedule_id": "id-a",
                    "options": {**options, "robot_id": "mop"},
                },
                {
                    "schedule_id": "id-b",
                    "options": {**options, "robot_id": "vac"},
                },
            ],
        }
        calls: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            calls.append(request.method)
            self.assertEqual(request.url.host, "account.example")
            self.assertIn("/execute-api/", request.headers["authorization"])
            self.assertEqual(
                request.headers["x-amz-content-sha256"],
                hashlib.sha256(request.content).hexdigest(),
            )
            path = b"/api/v1/households/home%2Fa/settings/schedule"
            if request.method == "POST":
                self.assertEqual(request.url.raw_path, path)
                self.assertEqual(
                    json.loads(request.content),
                    {
                        "schedules": [
                            {"options": {**options, "robot_id": "vac"}},
                            {"options": {**options, "robot_id": "mop"}},
                        ]
                    },
                )
                return httpx2.Response(200, json=group)
            if request.method == "GET":
                self.assertEqual(request.url.raw_path, path)
                return httpx2.Response(
                    200, json={"household_schedules": [group]}
                )
            self.assertEqual(request.url.raw_path, path + b"/quiet%2Fone")
            if request.method == "PUT":
                self.assertEqual(
                    json.loads(request.content),
                    {
                        "schedules": [
                            {
                                "schedule_id": "id-b",
                                "options": {**updated, "robot_id": "vac"},
                            },
                            {
                                "schedule_id": "id-a",
                                "options": {**updated, "robot_id": "mop"},
                            },
                        ]
                    },
                )
            else:
                self.assertEqual(request.content, b"")
            return httpx2.Response(204)

        client, _ = await self.client(login, respond)
        self.assertEqual(
            await client.create_do_not_disturb_schedule(home, night),
            "quiet/one",
        )
        mop, vac = await client.do_not_disturb_schedules(home)
        await client.replace_do_not_disturb_schedule(home, vac, nap)
        await client.delete_do_not_disturb_schedule(home, mop)
        self.assertEqual(calls, ["POST", "GET", "PUT", "DELETE"])

    async def test_signed_smart_clean_creation_checks_all_household_assignments(
        self,
    ):
        (home,) = parse_households(
            [
                {
                    "household_id": "home",
                    "household_name": "Home",
                    "household_robots": [
                        {"robot_id": "mop"},
                        {"robot_id": "vac"},
                    ],
                }
            ]
        )
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "routine",
                    "smart_clean": {"robot_id": "mop", "pmap_id": "floor"},
                    "commanddefs": [
                        {
                            "robot_id": "mop",
                            "command": "start",
                            "smart_clean_id": "recommendation",
                        }
                    ],
                }
            ]
        )
        entry = ScheduledSmartClean(
            favorite=favorite,
            days=frozenset({Day.SATURDAY, Day.SUNDAY}),
            local_time=time(8, 5),
            enabled=True,
            repeats_weekly=True,
            name="Weekend",
            timebox_minutes=30,
        )
        calls: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            calls.append(request.method)
            self.assertEqual(
                request.url.raw_path,
                b"/api/v1/households/home/settings/schedule",
            )
            self.assertEqual(request.url.host, "account.example")
            self.assertIn("/execute-api/", request.headers["authorization"])
            self.assertEqual(
                json.loads(request.content),
                {
                    "schedules": [
                        {
                            "options": {
                                "frequency": "WEEKLY",
                                "enabled": True,
                                "name": "Weekend",
                                "start": {"day": [0, 6], "hour": 8, "min": 5},
                                "robot_id": robot,
                                "commands": [
                                    {
                                        "favorite_id": "routine",
                                        "params": {"timebox": 30},
                                    }
                                ],
                            }
                        }
                        for robot in ("mop", "vac")
                    ]
                },
            )
            return httpx2.Response(
                200,
                json={
                    "household_schedule_id": "created",
                    "schedules": [
                        {
                            "schedule_id": "id-b",
                            "options": {"robot_id": "vac"},
                        },
                        {
                            "schedule_id": "id-a",
                            "options": {"robot_id": "mop"},
                        },
                    ],
                },
            )

        client, _ = await self.client(login, respond)
        self.assertEqual(
            await client.create_smart_clean_schedule(home, entry), "created"
        )
        self.assertEqual(calls, ["POST"])

    async def test_signed_household_edits_match_robot_ids_across_reordered_assignments(
        self,
    ):
        (home,) = parse_households(
            [
                {
                    "household_id": "home/a",
                    "household_name": "Home",
                    "household_robots": [
                        {"robot_id": "mop"},
                        {"robot_id": "vac"},
                    ],
                }
            ]
        )
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "morning",
                    "smart_clean": {"robot_id": "mop", "pmap_id": "floor"},
                    "commanddefs": [
                        {
                            "robot_id": "mop",
                            "command": "start",
                            "smart_clean_id": "plan",
                        }
                    ],
                }
            ]
        )
        calls: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            calls.append(request.method)
            self.assertEqual(request.url.host, "account.example")
            self.assertIn("/execute-api/", request.headers["authorization"])
            self.assertEqual(
                request.headers["x-amz-content-sha256"],
                hashlib.sha256(request.content).hexdigest(),
            )
            path = b"/api/v1/households/home%2Fa/settings/schedule"
            if request.method == "GET":
                self.assertEqual(request.url.raw_path, path)
                return httpx2.Response(
                    200,
                    json={
                        "household_schedules": [
                            {
                                "household_schedule_id": "shared/one",
                                "schedules": [
                                    {
                                        "schedule_id": key,
                                        "options": {
                                            "robot_id": robot,
                                            "frequency": "ONCE",
                                            "enabled": False,
                                            "start": {
                                                "day": [2],
                                                "hour": 0,
                                                "min": 0,
                                            },
                                            "commands": [
                                                {"favorite_id": "morning"}
                                            ],
                                        },
                                    }
                                    for robot, key in (
                                        ("vac", "row-b"),
                                        ("mop", "row-a"),
                                    )
                                ],
                            }
                        ]
                    },
                )
            self.assertEqual(request.url.raw_path, path + b"/shared%2Fone")
            if request.method == "PUT":
                self.assertEqual(
                    json.loads(request.content),
                    {
                        "schedules": [
                            {
                                "schedule_id": key,
                                "options": {
                                    "robot_id": robot,
                                    "frequency": "WEEKLY",
                                    "enabled": True,
                                    "name": "Early",
                                    "start": {
                                        "day": [0, 2],
                                        "hour": 7,
                                        "min": 15,
                                    },
                                    "commands": [
                                        {
                                            "favorite_id": "morning",
                                            "params": {"timebox": 15},
                                        }
                                    ],
                                },
                            }
                            for robot, key in (
                                ("mop", "row-a"),
                                ("vac", "row-b"),
                            )
                        ]
                    },
                )
            else:
                self.assertEqual(request.method, "DELETE")
                self.assertEqual(request.content, b"")
            return httpx2.Response(204)

        client, _ = await self.client(login, respond)
        vacuum, mop = await client.smart_clean_schedules(home)
        self.assertEqual(
            vacuum.schedule_ids_by_robot, {"mop": "row-a", "vac": "row-b"}
        )
        self.assertIn("row-a", repr(vacuum))
        entry = ScheduledSmartClean(
            favorite=favorite,
            days=frozenset({Day.SUNDAY, Day.TUESDAY}),
            local_time=time(7, 15),
            enabled=True,
            repeats_weekly=True,
            name="Early",
            timebox_minutes=15,
        )
        await client.replace_smart_clean_schedule(home, vacuum, entry)
        await client.delete_smart_clean_schedule(home, mop)
        self.assertEqual(calls, ["GET", "PUT", "DELETE"])

    async def test_unsupported_clean_scores_hide_robot_id(self):
        error = {
            "errorType": "AspenError.InvalidEvent",
            "errorMessage": "Robot private-id does not support smart clean",
        }
        client, _ = await self.client(
            login, lambda request: httpx2.Response(400, json=error)
        )
        maps = parse_smart_maps([{"pmap_id": "floor", "active_pmapv_id": "v"}])
        with self.assertRaisesRegex(
            CloudResponseError, "Smart Clean"
        ) as caught:
            await client.clean_scores(maps)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertNotIn("private-id", str(caught.exception))
        error["errorMessage"] = "Other private-id error"
        with self.assertRaises(CloudResponseError) as caught:
            await client.clean_scores(maps)
        self.assertEqual(
            str(caught.exception), "Classic service returned HTTP 400"
        )

    async def test_clean_scores_preserve_partial_map_errors_and_room_revisions(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "account.example")
            self.assertEqual(
                request.url.raw_path,
                b"/api/v1/pmaps/clean-score?pmap_id=a%2Fb,other",
            )
            self.assertIn("/execute-api/", request.headers["authorization"])
            return httpx2.Response(
                200,
                json={
                    "clean_score_ranges": [0.4, 0.7],
                    "clean_scores": [
                        {
                            "pmap_id": "a/b",
                            "active_pmapv_id": "v",
                            "user_pmapv_id": "u",
                            "smart_clean_id": "plan",
                            "regions": [
                                {
                                    "region_id": room,
                                    "clean_score": score,
                                    "updated_ts": 0,
                                    "last_updated_by": "unit",
                                }
                                for room, score in (
                                    ("1", 0),
                                    ("2", -1),
                                    ("3", 1.2),
                                )
                            ],
                        },
                        {
                            "pmap_id": "other",
                            "error": {
                                "code": 404,
                                "description": "Unavailable",
                            },
                        },
                    ],
                },
            )

        client, _ = await self.client(login, respond)
        floor: MapRecord = {
            "pmap_id": "a/b",
            "active_pmapv_id": "v",
            "user_pmapv_id": "u",
        }
        other: MapRecord = {**floor, "pmap_id": "other"}
        floor["active_pmapv_details"] = {
            "regions": [{"id": "1", "name": "Hall"}]
        }
        maps = parse_smart_maps(
            [floor, other],
            robot_id="unit",
        )
        result, error = (
            await client.clean_scores(iter([*maps, maps[0]]))
        ).maps
        self.assertEqual(error, CleanScoreError("other", 404, "Unavailable"))
        if isinstance(result, CleanScoreError):
            self.fail(result)
        self.assertIsNone(result.last_processed)
        self.assertEqual([r.score for r in result.rooms], [0, None, None])
        self.assertEqual(result.rooms[0].name, "Hall")
        self.assertEqual(
            result.rooms[0].updated_at, datetime(1970, 1, 1, tzinfo=UTC)
        )
        for key in ("active_pmapv_id", "user_pmapv_id"):
            old = floor.copy()
            old[key] = "old"
            stale = parse_smart_maps([old], robot_id="unit")
            result, _ = (await client.clean_scores([*stale, maps[1]])).maps
            if isinstance(result, CleanScoreError):
                self.fail(result)
            self.assertIsNone(result.rooms[0].name)

    async def test_household_schedules_and_favorites_share_the_account_gateway(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "account.example")
            self.assertIn("/execute-api/", request.headers["authorization"])
            if request.url.path == "/api/v1/user/households":
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "household_id": "one/two",
                            "household_name": "Home",
                            "household_robots": [
                                {"robot_id": "mop"},
                                {"robot_id": "vacuum"},
                            ],
                        }
                    ],
                )
            if request.url.path == "/api/v1/user/favorites":
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "favorite_id": "plan",
                            "name": "Afternoon",
                            "smart_clean": {
                                "robot_id": "mop",
                                "pmap_id": "floor",
                            },
                        }
                    ],
                )
            self.assertEqual(
                request.url.raw_path,
                b"/api/v1/households/one%2Ftwo/settings/schedule",
            )
            return httpx2.Response(
                200,
                json={
                    "household_schedules": [
                        {
                            "household_schedule_id": "group",
                            "schedules": [
                                {
                                    "schedule_id": "schedule-" + robot_id,
                                    "options": {
                                        "robot_id": robot_id,
                                        "enabled": True,
                                        "frequency": "WEEKLY",
                                        "start": {
                                            "hour": 15,
                                            "min": 45,
                                            "day": [1, 4],
                                        },
                                        "commands": [
                                            {
                                                "favorite_id": "plan",
                                                "params": {"timebox": 30},
                                            }
                                        ],
                                    },
                                }
                                for robot_id in ("mop", "vacuum")
                            ],
                        }
                    ]
                },
            )

        client, _ = await self.client(login, respond)
        (household,) = await client.households()
        self.assertEqual(household.robot_ids, ("mop", "vacuum"))
        favorites = await client.favorites()
        first, second = await client.smart_clean_schedules(
            household, favorites=iter(favorites)
        )
        self.assertIs(first.favorite, favorites[0])
        self.assertIs(second.favorite, favorites[0])
        self.assertEqual(first.household_id, "one/two")
        self.assertEqual(
            (first.robot_id, second.robot_id), household.robot_ids
        )
        self.assertEqual(
            (first.schedule_id, second.schedule_id),
            ("schedule-mop", "schedule-vacuum"),
        )
        self.assertEqual(
            first.household_schedule_id, second.household_schedule_id
        )
        self.assertEqual(first.timebox_minutes, 30)

    async def test_favorite_names_use_maps_from_the_matching_robot_gateway(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertIn("/execute-api/", request.headers["authorization"])
            if request.url.host == "robot.example":
                self.assertEqual(request.url.path, "/stage/v1/mop/pmaps")
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "pmap_id": "floor",
                            "active_pmapv_id": "active",
                            "user_pmapv_id": "edit",
                            "active_pmapv_details": {
                                "zones": [{"id": "3", "name": "Table"}]
                            },
                        }
                    ],
                )
            self.assertEqual(
                str(request.url),
                "https://account.example/api/v1/user/favorites",
            )
            return httpx2.Response(
                200,
                json=[
                    {
                        "favorite_id": "one",
                        "commanddefs": [
                            {
                                "command": "start",
                                "robot_id": "mop",
                                "pmap_id": "floor",
                                "user_pmapv_id": "edit",
                                "regions": [{"region_id": "3", "type": "zid"}],
                            }
                        ],
                    }
                ],
            )

        client, session = await self.client(login, respond)
        (mop,) = await session.robots()
        maps = await client.smart_maps(mop)
        (favorite,) = await client.favorites(smart_maps=maps)
        targets = favorite.commands[0].targets
        if targets is None:
            self.fail("Missing favorite targets")
        self.assertEqual(targets[0].name, "Table")

    async def test_account_favorites_do_not_use_the_robot_deployment(self):
        async def login() -> LoginResponse:
            return {**login_response(), "robots": {}}

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url),
                "https://account.example/api/v1/user/favorites",
            )
            self.assertIn("/execute-api/", request.headers["authorization"])
            return httpx2.Response(
                200,
                json=[
                    {
                        "favorite_id": "morning",
                        "commanddefs": [
                            {"command": "start", "robot_id": "vacuum"}
                        ],
                    }
                ],
            )

        client, session = await self.client(login, respond)
        self.assertEqual(await session.robots(), ())
        (favorite,) = await client.favorites()
        self.assertEqual(favorite.favorite_id, "morning")
        self.assertEqual(favorite.commands[0].robot_id, "vacuum")

    async def test_dock_history_uses_robot_deployment_and_app_default_age(
        self,
    ):
        async def login() -> LoginResponse:
            data = login_response()
            data["robots"]["vacuum"] = {
                **data["robots"].pop("mop"),
                "sku": "i710020",
            }
            return data

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                str(request.url),
                "https://robot.example/stage/v1/evachistory?robotId=vacuum&maxAge=90",
            )
            self.assertIn("/execute-api/", request.headers["authorization"])
            return httpx2.Response(
                200, json={"EvacReports": [], "LifetimeData": []}
            )

        client, session = await self.client(login, respond)
        (robot,) = await session.robots()
        history = await client.dock_history(robot)
        self.assertEqual(history.reports, ())
        self.assertEqual(history.lifetime, ())
