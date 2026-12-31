"""Constructed Classic Smart Clean recommendations and mission reports."""

import unittest
from copy import deepcopy
from datetime import UTC, datetime
from typing import cast, override
from unittest.mock import patch

import httpx

from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import AccountRobot, parse_account_robots
from roombapy_cloud.commands import (
    CommandParameters,
    CommandPayload,
    SmartCleanModification,
)
from roombapy_cloud.controls import ControlClient
from roombapy_cloud.favorites import (
    FavoriteRecord,
    SmartCleanRecord,
    parse_favorites,
)
from roombapy_cloud.maps import MapRecord, SmartMap, parse_smart_maps
from roombapy_cloud.missions import parse_mission_history
from roombapy_cloud.scores import (
    CleanScoreMapRecord,
    CleanScores,
    parse_clean_scores,
)
from roombapy_cloud.shadows import ShadowSnapshot, parse_software
from tests.assertions import present
from tests.fixtures import MISSION
from tests.publisher import PublisherMock


def smart_robot(supported: int = 1) -> AccountRobot:
    (robot,) = parse_account_robots(
        {
            "robots": {
                "unit": {
                    "sku": "c710020",
                    "password": "dummy",
                    "cap": {"maps": 3, "pmaps": 9, "oMode": 6, "multiPass": 2},
                    "digiCap": {"smartClean": supported},
                }
            }
        }
    )
    return robot


class SmartClean(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.robot: AccountRobot
        self.publisher: PublisherMock
        self.client: ControlClient
        self.floor: MapRecord
        self.maps: list[SmartMap]
        self.command: CommandPayload
        self.data: SmartCleanRecord
        self.row: FavoriteRecord

    @override
    def setUp(self) -> None:
        self.robot = smart_robot()
        self.publisher = PublisherMock()
        self.client = ControlClient(self.publisher, robot_topic_prefix="test")
        self.floor = {
            "pmap_id": "floor",
            "active_pmapv_id": "active",
            "user_pmapv_id": "edited",
            "active_pmapv_details": {"regions": [{"id": "3", "name": "Hall"}]},
        }
        self.maps = parse_smart_maps([self.floor], robot_id="unit")
        self.command = {
            "command": "start",
            "smart_clean_id": "recommendation-key",
            "smart_clean_modified": 0,
            "robot_id": "unit",
            "id": "1",
            "pmap_id": "floor",
            "ordered": 1,
            "regions": [
                {
                    "type": "rid",
                    "region_id": "3",
                    "params": cast(
                        "CommandParameters",
                        cast(
                            "object",
                            {
                                "operatingMode": 2,
                                "scrub": 0,
                                "padWetness": {"disposable": 2, "reusable": 2},
                                "twoPass": False,
                                "noAutoPasses": True,
                            },
                        ),
                    ),
                }
            ],
        }
        self.data = {
            "smart_clean_id": "recommendation-key",
            "pmap_id": "floor",
            "active_pmapv_id": "active",
            "user_pmapv_id": "edited",
            "updated_ts": 100,
            "last_updated_by": "batch_decay",
            "mission_last_processed": {
                "nMssn": 0,
                "startTime": 0,
                "missionId": "private-mission",
            },
            "commanddefs": [self.command],
        }
        self.row = {
            "favorite_id": "routine",
            "commanddefs": [self.command],
            "smart_clean": {"pmap_id": "floor", "robot_id": "unit"},
            "smart_clean_data": self.data,
        }

    async def test_recommendation_uses_first_matching_robot_and_skips_missing_maps(
        self,
    ):
        other = deepcopy(self.row)
        other["favorite_id"] = "other"
        assert "smart_clean" in other
        other["smart_clean"]["robot_id"] = "other"
        assert "commanddefs" in other
        other["commanddefs"][0]["robot_id"] = "other"
        maps = parse_smart_maps(
            [
                {**self.floor, "pmap_id": "unavailable"},
                {**self.floor, "robot_ids": ["other", "unit"]},
            ],
            robot_id="unit",
        )
        calls: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(
                200,
                json=[
                    other,
                    {"favorite_id": "ordinary"},
                    {**self.row, "deleted": True, "favorite_id": "deleted"},
                    self.row,
                    {**self.row, "favorite_id": "later"},
                ],
            )

        async with httpx.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="demo")
            with self.assertRaises(ValueError):
                await client.smart_clean_recommendations([])
            (favorite,) = await client.smart_clean_recommendations(iter(maps))
        self.assertEqual(calls, ["/v1/user/favorites"])
        self.assertEqual(favorite.favorite_id, "routine")
        self.assertEqual(present(favorite.commands[0].targets)[0].name, "Hall")
        await self.client.start_favorite(self.robot, favorite, smart_maps=maps)
        self.publisher.publish.assert_awaited_once()

    def test_score_identity_includes_both_map_revisions_and_recommendation(
        self,
    ):
        (favorite,) = parse_favorites([self.row])
        details = present(favorite.smart_clean_data)
        assert "mission_last_processed" in self.data
        score: CleanScoreMapRecord = {
            "pmap_id": "floor",
            "active_pmapv_id": "active",
            "user_pmapv_id": "edited",
            "smart_clean_id": "recommendation-key",
            "regions": [],
            "mission_last_processed": self.data["mission_last_processed"],
        }

        def read(*rows: CleanScoreMapRecord) -> CleanScores:
            return parse_clean_scores(
                {
                    "clean_scores": [
                        {
                            "pmap_id": "other",
                            "error": {
                                "code": 404,
                                "description": "Unavailable",
                            },
                        },
                        *rows,
                    ],
                    "clean_score_ranges": [0.4, 0.7],
                }
            )

        result = present(details.matching_scores(read(score)))
        self.assertIsNone(details.matching_scores(read(score, score)))
        last = present(result.last_processed)
        self.assertEqual(last.number, 0)
        self.assertEqual(last.started_at, datetime.fromtimestamp(0, UTC))
        for key in (
            "pmap_id",
            "active_pmapv_id",
            "user_pmapv_id",
            "smart_clean_id",
        ):
            with self.subTest(key=key):
                changed = score.copy()
                changed[key] = "different"
                self.assertIsNone(details.matching_scores(read(changed)))

    async def test_selected_recommendation_and_mission_identity(self):
        (favorite,) = parse_favorites([self.row], smart_maps=self.maps)
        details = present(favorite.smart_clean_data)
        self.assertEqual(details.last_mission_number, 0)
        self.assertEqual(
            details.last_mission_started_at, datetime.fromtimestamp(0, UTC)
        )
        self.assertEqual(details.last_mission_id, "private-mission")
        self.assertNotIn("private-mission", repr(favorite))
        self.assertNotIn("recommendation-key", repr(favorite))
        with patch("roombapy_cloud.controls.time", return_value=501):
            await self.client.start_favorite(
                self.robot, favorite, smart_maps=iter(self.maps)
            )
        (topic, _payload), options = self.publisher.last
        self.assertEqual(topic, "test/things/unit/cmd")
        self.assertEqual(options, {"qos": 1, "retain": False})
        body = self.publisher.last_command
        self.assertEqual(
            body,
            {
                "command": "start",
                "favorite_id": "routine",
                "smart_clean_id": "recommendation-key",
                "smart_clean_modified": 0,
                "time": 501,
                "initiator": "rmtApp",
                "pmap_id": "floor",
                "user_pmapv_id": "",
                "ordered": 1,
                "regions": [
                    {
                        "type": "rid",
                        "region_id": "3",
                        "params": {
                            "operatingMode": 2,
                            "padWetness": {"disposable": 2, "reusable": 2},
                            "twoPass": False,
                            "noAutoPasses": True,
                        },
                    }
                ],
            },
        )
        assert "smart_clean_modified" in body
        self.assertIs(type(body["smart_clean_modified"]), int)
        (mission,) = parse_mission_history(
            [{**MISSION, "nMssn": 7, "startTime": 502, "cmd": body}]
        )
        command = present(mission.command)
        self.assertIs(
            command.smart_clean_modified,
            SmartCleanModification.UNMODIFIED,
        )
        self.assertEqual(command.smart_clean_id, details.smart_clean_id)
        self.assertEqual(command.favorite_id, "routine")

    async def test_explicitly_unsupported_smart_clean_never_publishes(self):
        robot = smart_robot(0)
        (favorite,) = parse_favorites([self.row], smart_maps=self.maps)
        with self.assertRaisesRegex(
            ValueError, "does not support Smart Clean"
        ):
            await self.client.start_favorite(
                robot, favorite, smart_maps=self.maps
            )
        self.publisher.publish.assert_not_awaited()

    async def test_stale_revisions_cannot_label_or_start_a_recommendation(
        self,
    ):
        for key in ("active_pmapv_id", "user_pmapv_id"):
            record = self.floor.copy()
            record[key] = "stale"
            maps = parse_smart_maps([record], robot_id="unit")
            (favorite,) = parse_favorites([self.row], smart_maps=maps)
            self.assertIsNone(present(favorite.commands[0].targets)[0].name)
            with self.assertRaises(ValueError):
                await self.client.start_favorite(
                    self.robot, favorite, smart_maps=maps
                )
        self.publisher.publish.assert_not_awaited()

    async def test_incomplete_conflicting_or_modified_commands_never_publish(
        self,
    ):
        for key in ("smart_clean_id", "commanddefs"):
            row = deepcopy(self.row)
            assert "smart_clean_data" in row
            if key == "smart_clean_id":
                row["smart_clean_data"]["smart_clean_id"] = "other"
            else:
                row["smart_clean_data"]["commanddefs"] = []
            (favorite,) = parse_favorites([row])
            with self.assertRaises(ValueError):
                await self.client.start_favorite(
                    self.robot, favorite, smart_maps=self.maps
                )
        for field in ("smart_clean", "smart_clean_data"):
            row = deepcopy(self.row)
            del row[field]
            (favorite,) = parse_favorites([row])
            with self.assertRaises(ValueError):
                await self.client.start_favorite(
                    self.robot, favorite, smart_maps=self.maps
                )
        self.command["smart_clean_modified"] = 1
        (favorite,) = parse_favorites([self.row])
        self.assertIs(
            favorite.commands[0].smart_clean_modified,
            SmartCleanModification.USER_MODIFIED,
        )
        with self.assertRaises(ValueError):
            await self.client.start_favorite(
                self.robot, favorite, smart_maps=self.maps
            )
        self.publisher.publish.assert_not_awaited()

    def test_unknown_modification_is_preserved_and_boolean_is_invalid(self):
        report: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {"lastCommand": self.command}},
        }
        self.command["smart_clean_modified"] = 7
        self.assertEqual(
            present(parse_software(report).last_command).smart_clean_modified,
            7,
        )
        self.command["smart_clean_modified"] = False
        self.assertRaises(TypeError, parse_software, report)
