"""Synthetic one-time teams following Android's configuration and start sequence."""

import asyncio
import json
import unittest
from dataclasses import replace
from typing import TypedDict, cast, override
from unittest.mock import patch

import httpx2

from roombapy_cloud import (
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    CloudResponseError,
    Favorite,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.commands import AreaTarget, AreaType, CommandPayload
from roombapy_cloud.controls import ControlClient
from roombapy_cloud.discovery import parse_app_services
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.session import AccountSession, LoginResponse
from roombapy_cloud.teaming import TeamAction, TeamConfigurationRecord
from tests.assertions import present
from tests.fixtures import login_response
from tests.publisher import PublisherMock


def configuration(
    team_id: str, *, partner: str = "mop", cancelled: bool = False
) -> TeamConfigurationRecord:
    return {
        "secondary_robot_id": partner,
        "teaming_type": "onetime",
        "onetime_data": {
            "team_id": team_id,
            "cmd": {"command": "start"},
            "cancelled": cancelled,
            "ignore_primary_failure": False,
        },
    }


class TeamRequest(TypedDict, total=False):
    teaming_data: TeamAction


class OneTimeTeaming(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.primary: Cleaning
        self.secondary: Cleaning
        self.reply: list[TeamConfigurationRecord]
        self.failure: str | None
        self.requests: list[tuple[str, str, TeamRequest | None]]
        self.publisher: PublisherMock
        self.controls: ControlClient
        self.cloud: Gateway

    @override
    async def asyncSetUp(self) -> None:
        mop, vacuum = read_inventory(
            {
                "robots": {
                    "mop": {
                        "sku": "m610020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                    "vac": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"team": 1, "multiPass": 2},
                    },
                }
            }
        ).robots
        self.primary = Cleaning(
            robot=vacuum,
            preferences=CleaningPreferences(passes=CleaningPasses.SINGLE),
        )
        self.secondary = Cleaning(robot=mop)
        self.requests = []
        self.reply = [configuration("ready123")]
        self.failure = None
        self.publisher = PublisherMock()
        self.controls = ControlClient(
            self.publisher, robot_topic_prefix="robots"
        )
        self.enterContext(
            patch(
                "roombapy_cloud.teaming.choice", side_effect="taken123ready123"
            )
        )
        self.enterContext(
            patch("roombapy_cloud.controls.time", return_value=123.8)
        )
        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://gateway.example",
                transport=httpx2.MockTransport(self.respond),
            )
        )
        self.cloud = Gateway(http, app_id="demo")

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.requests.append(
            (
                request.method,
                path,
                cast("TeamRequest", json.loads(request.content))
                if request.content
                else None,
            )
        )
        if path == self.failure:
            return httpx2.Response(503)
        if path == "/v1/vac/team":
            return httpx2.Response(
                200, json={"teaming": {"primary": [configuration("taken123")]}}
            )
        if path == "/v1/vac/team/config":
            self.publisher.publish.assert_not_awaited()
            return httpx2.Response(
                200, json={"teaming": {"primary": self.reply}}
            )
        if path == "/v1/vac/team/command":
            return httpx2.Response(204)
        raise AssertionError("Unexpected team request")

    def team_favorite(self) -> Favorite:
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "pair",
                    "order": "series",
                    "commanddefs": [
                        {
                            "command": "start",
                            "id": "1",
                            "robot_id": "mop",
                            "select_all": True,
                        },
                        {
                            "command": "start",
                            "id": "1",
                            "robot_id": "vac",
                            "select_all": True,
                            "params": {"twoPass": False, "noAutoPasses": True},
                        },
                    ],
                }
            ]
        )
        return favorite

    async def test_team_favorite_uses_robot_roles_and_links_both_commands(
        self,
    ):
        vacuum = replace(
            self.primary.robot,
            capabilities=replace(
                self.primary.robot.capabilities, supports_persistent_maps=True
            ),
        )
        expected: CommandPayload = {"command": "start", "favorite_id": "pair"}
        reply = self.reply[0]
        assert "onetime_data" in reply
        reply["onetime_data"]["cmd"] = expected
        confirmed = await self.cloud.start_team_favorite(
            vacuum,
            self.secondary.robot,
            self.team_favorite(),
            ignore_primary_failure=False,
            controls=self.controls,
        )
        self.assertEqual(confirmed.secondary_command.favorite_id, "pair")
        request = present(self.requests[1][2])
        assert "teaming_data" in request
        self.assertEqual(request["teaming_data"]["cmd"], expected)
        self.assertEqual(len(self.requests), 2)
        self.publisher.publish.assert_awaited_once()
        topic, payload = self.publisher.last.args
        self.assertEqual(topic, "robots/things/vac/cmd")
        self.assertEqual(
            json.loads(payload),
            {
                "command": "start",
                "favorite_id": "pair",
                "time": 123,
                "initiator": "rmtApp",
                "params": {
                    "twoPass": False,
                    "noAutoPasses": True,
                    "team": {"team_id": "ready123"},
                },
            },
        )

    async def test_team_map_failure_precedes_registration(self):
        self.failure = "/v1/mop/pmaps"
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "pair",
                    "order": "series",
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "vac",
                            "select_all": True,
                        },
                        {
                            "command": "start",
                            "robot_id": "mop",
                            "ordered": 0,
                            "pmap_id": "floor",
                            "user_pmapv_id": "edited",
                            "regions": [{"region_id": "3", "type": "rid"}],
                        },
                    ],
                }
            ]
        )
        with self.assertRaises(CloudResponseError):
            await self.cloud.start_team_favorite(
                self.primary.robot,
                self.secondary.robot,
                favorite,
                ignore_primary_failure=False,
                controls=self.controls,
            )
        self.assertEqual(self.requests, [("GET", self.failure, None)])
        self.publisher.publish.assert_not_awaited()

    async def test_team_favorite_requires_matching_confirmation(self):
        vacuum = replace(
            self.primary.robot,
            capabilities=replace(
                self.primary.robot.capabilities, supports_static_maps=True
            ),
        )
        with self.assertRaisesRegex(ValueError, "confirm"):
            await self.cloud.start_team_favorite(
                vacuum,
                self.secondary.robot,
                self.team_favorite(),
                ignore_primary_failure=False,
            )
        self.assertEqual(len(self.requests), 2)
        self.publisher.publish.assert_not_awaited()

    async def test_team_favorite_checks_all_participants_before_registration(
        self,
    ):
        for primary, secondary in (
            (self.secondary.robot, self.primary.robot),
            (self.primary.robot, self.primary.robot),
            (
                self.primary.robot,
                replace(self.secondary.robot, robot_id="other"),
            ),
        ):
            with self.assertRaises(ValueError):
                await self.cloud.start_team_favorite(
                    primary,
                    secondary,
                    self.team_favorite(),
                    ignore_primary_failure=False,
                )
        self.assertEqual(self.requests, [])

    async def test_map_support_on_the_mop_alone_does_not_link_the_team(
        self,
    ) -> None:
        maps = 3

        async def login() -> LoginResponse:
            data = login_response()
            data["robots"]["mop"]["cap"] = {"team": 1, "maps": 3}
            data["robots"]["vac"] = {
                "sku": "i710020",
                "password": "dummy",
                "svcDeplId": "robot",
                "cap": {"team": 1, "multiPass": 2, "maps": maps},
            }
            return data

        session = await self.enterAsyncContext(AccountSession(login))
        services = parse_app_services(
            {
                "current_deployment": "robot",
                "deployments": {
                    "robot": {"httpBaseAuth": "https://gateway.example"}
                },
            }
        )
        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(self.respond))
        )
        cloud = Gateway(
            http, app_id="demo", services=services, session=session
        )
        mop, vacuum = await session.robots()
        maps = 0
        _ = await session.robots(refresh=True)
        action = await cloud.start_team_favorite(
            vacuum, mop, self.team_favorite(), ignore_primary_failure=False
        )
        self.assertIsNone(action.secondary_command.favorite_id)
        self.assert_gateway_start()

    async def test_gateway_configuration_before_primary_with_shared_id(self):
        action = await self.cloud.start_teaming(
            self.primary, self.secondary, ignore_primary_failure=False
        )
        self.assertEqual(action.team_id, "ready123")
        self.assert_gateway_start()

    def assert_gateway_start(self) -> None:
        self.assertEqual(
            self.requests,
            [
                ("GET", "/v1/vac/team", None),
                (
                    "POST",
                    "/v1/vac/team/config",
                    {
                        "secondary_robot_id": "mop",
                        "teaming_type": "onetime",
                        "teaming_data": {
                            "team_id": "ready123",
                            "cmd": {"command": "start"},
                            "ignore_primary_failure": False,
                        },
                    },
                ),
                (
                    "POST",
                    "/v1/vac/team/command",
                    {
                        "command": {
                            "command": "start",
                            "time": 123,
                            "initiator": "rmtApp",
                            "params": {
                                "team": {"team_id": "ready123"},
                                "noAutoPasses": True,
                                "twoPass": False,
                            },
                        }
                    },
                ),
            ],
        )

    async def test_mqtt_primary_with_targeted_secondary(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}]
                    },
                }
            ],
            robot_id="mop",
        )
        (mop,) = read_inventory(
            {
                "robots": {
                    "mop": {
                        "sku": "m610020",
                        "password": "dummy",
                        "cap": {"maps": 3, "pmaps": 5, "team": 1},
                    }
                }
            }
        ).robots
        secondary = Cleaning(
            robot=mop,
            smart_map=floor,
            targets=(AreaTarget("3", AreaType.ROOM),),
        )
        expected: CommandPayload = {
            "command": "start",
            "pmap_id": "floor",
            "user_pmapv_id": "v",
            "ordered": 0,
            "regions": [{"region_id": "3", "type": "rid"}],
        }
        reply = self.reply[0]
        assert "onetime_data" in reply
        reply["onetime_data"].update(cmd=expected, ignore_primary_failure=True)
        await self.cloud.start_teaming(
            self.primary,
            secondary,
            ignore_primary_failure=True,
            controls=self.controls,
        )
        self.assertEqual(len(self.requests), 2)
        request = present(self.requests[1][2])
        assert "teaming_data" in request
        data = request["teaming_data"]
        self.assertEqual(data["cmd"], expected)
        assert "ignore_primary_failure" in data
        self.assertIs(data["ignore_primary_failure"], True)
        self.publisher.publish.assert_awaited_once()
        args, kwargs = self.publisher.last
        self.assertEqual(args[0], "robots/things/vac/cmd")
        self.assertEqual(kwargs, {"qos": 1, "retain": False})
        self.assertEqual(
            json.loads(args[1])["params"]["team"], {"team_id": "ready123"}
        )

    async def test_unconfirmed_configuration_never_starts_either_transport(
        self,
    ):
        different_command = configuration("ready123")
        assert "onetime_data" in different_command
        different_command["onetime_data"]["cmd"] = {"command": "dock"}
        different_policy = configuration("ready123")
        assert "onetime_data" in different_policy
        different_policy["onetime_data"]["ignore_primary_failure"] = True
        for reply in (
            [different_command],
            [different_policy],
            [],
            [configuration("other")],
            [configuration("ready123", partner="other")],
            [configuration("ready123", cancelled=True)],
            [configuration("ready123")] * 2,
        ):
            self.reply = reply
            with (
                patch("roombapy_cloud.teaming.choice", side_effect="ready123"),
                self.assertRaisesRegex(ValueError, "confirm"),
            ):
                await self.cloud.start_teaming(
                    self.primary,
                    self.secondary,
                    ignore_primary_failure=False,
                    controls=self.controls,
                )
        self.publisher.publish.assert_not_awaited()
        self.assertFalse(
            any(path.endswith("/command") for _, path, _ in self.requests)
        )

    async def test_failed_registration_does_not_start_primary(self):
        self.failure = "/v1/vac/team/config"
        with self.assertRaises(CloudResponseError):
            await self.cloud.start_teaming(
                self.primary, self.secondary, ignore_primary_failure=False
            )
        self.assertEqual(
            [method for method, _, _ in self.requests], ["GET", "POST"]
        )

    async def test_failure_after_registration_never_replays_or_falls_back(
        self,
    ):
        self.failure = "/v1/vac/team/command"
        with self.assertRaises(CloudResponseError):
            await self.cloud.start_teaming(
                self.primary, self.secondary, ignore_primary_failure=False
            )
        self.assertEqual(len(self.requests), 3)

    async def test_cancelled_publisher_does_not_fall_back_to_http(self):
        self.publisher.publish.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.cloud.start_teaming(
                self.primary,
                self.secondary,
                ignore_primary_failure=False,
                controls=self.controls,
            )
        self.publisher.publish.assert_awaited_once()
        self.assertEqual(len(self.requests), 2)

    async def test_invalid_mqtt_destination_prevents_registration(self):
        invalid = replace(
            self.primary, robot=replace(self.primary.robot, robot_id="bad/id")
        )
        with self.assertRaisesRegex(ValueError, "thing name"):
            await self.cloud.start_teaming(
                invalid,
                self.secondary,
                ignore_primary_failure=True,
                controls=self.controls,
            )
        self.assertEqual(self.requests, [])

    async def test_invalid_roles_and_targets_fail_before_registration(self):
        for primary, secondary in (
            (self.secondary, self.primary),
            (self.primary, self.primary),
            (
                self.primary,
                Cleaning(
                    robot=self.secondary.robot,
                    targets=(AreaTarget("3", AreaType.ROOM),),
                ),
            ),
        ):
            with self.assertRaises(ValueError):
                await self.cloud.start_teaming(
                    primary, secondary, ignore_primary_failure=False
                )
        self.assertEqual(self.requests, [])
