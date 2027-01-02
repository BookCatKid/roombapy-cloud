"""Read-only cleaning previews over a synthetic Classic gateway."""

import io
import json
import unittest
from calendar import Day
from contextlib import redirect_stdout
from datetime import time
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

import httpx2

from roombapy_cloud import (
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    RoombaCloudClient,
    ScheduledCleaning,
)
from roombapy_cloud.cli import _show
from roombapy_cloud.durations import EstimateConfidence
from roombapy_cloud.favorites import parse_favorites
from tests.assertions import present

if TYPE_CHECKING:
    from roombapy_cloud.account import AccountRobot, LoginPayload
    from roombapy_cloud.estimates import TimeEstimateRow, ZoneEstimateRecord
    from roombapy_cloud.maps import MapRecord


class CleaningPreviews(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.reads: list[str]
        self.client: RoombaCloudClient
        self.robot: AccountRobot
        self.other: AccountRobot
        self.floor: MapRecord
        self.zones: list[ZoneEstimateRecord]

    @override
    async def asyncSetUp(self) -> None:
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        records = cast("dict[str, object]", json.loads(path.read_text()))
        login = cast("LoginPayload", records["/v2/login"])
        robot = login["robots"]["downstairs"]
        assert "cap" in robot and robot["cap"] is not None
        robot["cap"].update(multiPass=2, sched=2)
        self.floor = cast("list[MapRecord]", records["/v1/downstairs/pmaps"])[
            0
        ]
        self.floor["user_pmapv_id"] = "edited"
        base: TimeEstimateRow = {
            "unit": "minute",
            "confidence": "GOOD_CONFIDENCE",
            "estimate": 8,
        }
        self.zones = [
            {"zone_id": "3", "time_estimates": [{**base, "estimate": 4}]}
        ]
        records["/v1/robots/downstairs/time-estimates"] = {
            "robot_id": "downstairs",
            "time_estimates": [{**base, "estimate": 55}],
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                base,
                                {
                                    **base,
                                    "estimate": 12,
                                    "confidence": "PARTIAL_CONFIDENCE",
                                    "params": {
                                        "twoPass": True,
                                        "noAutoPasses": True,
                                    },
                                },
                            ],
                        }
                    ],
                    "zones": self.zones,
                }
            ],
        }
        self.reads = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path not in ("/accounts.login", "/v2/login"):
                self.assertEqual(request.method, "GET")
                self.reads.append(request.url.path)
            return httpx2.Response(200, json=records[request.url.path])

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        self.client = await self.enterAsyncContext(
            RoombaCloudClient("demo@example.org", "offline", http=http)
        )
        self.robot, self.other = await self.client.robots()
        self.reads.clear()

    async def test_repeated_targets_keep_their_options_and_order(self) -> None:
        (floor,) = await self.client.smart_maps(self.robot)
        room = floor.room(
            "Kitchen",
            preferences=CleaningPreferences(passes=CleaningPasses.DOUBLE),
        )
        zone = floor.zone("Table")
        result = await self.client.preview_cleaning(
            self.robot, [room, zone, room, floor.room("Kitchen")], ordered=True
        )
        self.assertEqual(result.estimated_minutes, 36)
        self.assertEqual(
            [item.area.name for item in result.areas],
            ["Kitchen", "Table", "Kitchen", "Kitchen"],
        )
        self.assertEqual(
            [item.estimated_minutes for item in result.areas], [12, 4, 12, 8]
        )
        self.assertEqual(
            result.areas[0].confidence, EstimateConfidence.PARTIAL
        )
        self.assertIn("Kitchen", repr(result))
        self.assertEqual(
            self.reads,
            ["/v1/downstairs/pmaps", "/v1/robots/downstairs/time-estimates"],
        )

    async def test_typed_selection_preview_shares_command_for_all_kinds(
        self,
    ) -> None:
        (floor,) = await self.client.smart_maps(self.robot)
        table = await self.client.time_estimates(self.robot)
        self.reads.clear()
        double = CleaningPreferences(passes=CleaningPasses.DOUBLE)
        home = Cleaning.for_home(self.robot)
        home_preview = await self.client.preview_selection(
            self.robot, home, estimates=table
        )
        self.assertEqual(home_preview.estimated_minutes, 55)
        command = present(home_preview.command)
        self.assertEqual(command.name, "start")
        self.assertIsNone(command.map_id)
        self.assertIsNone(command.parameters)

        areas = Cleaning.for_areas(
            self.robot,
            [
                floor.room("Kitchen", preferences=double),
                floor.zone("Table"),
            ],
            ordered=True,
        )
        area_preview = await self.client.preview_selection(
            self.robot, areas, estimates=table
        )
        self.assertEqual(area_preview.estimated_minutes, 16)
        command = present(area_preview.command)
        self.assertEqual(command.map_id, "floor")
        self.assertEqual(command.user_map_version_id, "edited")
        self.assertIs(command.ordered, True)
        self.assertEqual(
            [target.area_id for target in present(command.targets)],
            ["3", "3"],
        )

        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "favorite",
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "downstairs",
                            "select_all": False,
                            "ordered": 1,
                            "pmap_id": "floor",
                            "pmapv_id": "revision",
                            "user_pmapv_id": "edited",
                            "regions": [
                                {"region_id": "3", "type": "zid"},
                                {
                                    "region_id": "3",
                                    "type": "rid",
                                    "params": {
                                        "twoPass": True,
                                        "noAutoPasses": True,
                                    },
                                },
                            ],
                        }
                    ],
                }
            ]
        )
        favorite_preview = await self.client.preview_selection(
            self.robot,
            favorite,
            smart_maps=(floor,),
            estimates=table,
        )
        self.assertEqual(favorite_preview.estimated_minutes, 16)
        self.assertEqual(
            [item.area.name for item in favorite_preview.areas],
            ["Table", "Kitchen"],
        )
        command = present(favorite_preview.command)
        self.assertEqual(command.favorite_id, "favorite")
        self.assertEqual(command.user_map_version_id, "edited")

        scheduled = ScheduledCleaning.weekly(
            {Day.MONDAY},
            time(7),
            areas=[
                floor.room("Kitchen", preferences=double),
                floor.zone("Table"),
            ],
            ordered=True,
        )
        scheduled_preview = await self.client.preview_selection(
            self.robot,
            scheduled,
            smart_maps=(floor,),
            estimates=table,
        )
        self.assertEqual(scheduled_preview.estimated_minutes, 16)
        command = present(scheduled_preview.command)
        self.assertEqual(command.map_id, "floor")
        self.assertEqual(command.user_map_version_id, "edited")
        self.assertIs(command.ordered, True)
        self.assertEqual(self.reads, [])

    async def test_explicit_pass_variants_are_not_assumed_for_a_plain_area(
        self,
    ) -> None:
        (floor,) = await self.client.smart_maps(self.robot)
        table = await self.client.time_estimates(self.robot)
        explicit = [e for e in table if e.parameters is not None]
        self.reads.clear()
        preview = await self.client.preview_cleaning(
            self.robot,
            [floor.room("Kitchen"), floor.zone("Table")],
            estimates=explicit,
        )
        self.assertIsNone(preview.estimated_minutes)
        room, zone = preview.areas
        self.assertIsNone(room.estimated_minutes)
        self.assertEqual(zone.available_estimates, ())
        (double,) = room.available_estimates
        self.assertEqual(double.minutes, 12)
        self.assertIsNotNone(double.parameters)
        self.assertIs(present(double.parameters).passes, CleaningPasses.DOUBLE)
        self.assertEqual(self.reads, [])

    async def test_first_match_rounded_to_zero_is_not_replaced(self) -> None:
        self.zones[0]["time_estimates"].insert(
            0,
            {
                "unit": "seconds",
                "estimate": 10,
                "confidence": "POOR_CONFIDENCE",
            },
        )
        (floor,) = await self.client.smart_maps(self.robot)
        preview = await self.client.preview_cleaning(
            self.robot, [floor.zone("Table")]
        )
        self.assertIsNone(preview.estimated_minutes)
        self.assertEqual(preview.areas[0].available_estimates, ())

    async def test_missing_area_prevents_partial_total(self) -> None:
        self.zones.clear()
        (floor,) = await self.client.smart_maps(self.robot)
        result = await self.client.preview_cleaning(
            self.robot, [floor.zone("Table"), floor.room("Kitchen")]
        )
        self.assertIsNone(result.estimated_minutes)
        self.assertEqual(
            [a.estimated_minutes for a in result.areas], [None, 8]
        )
        self.assertIsNone(result.areas[0].confidence)

    async def test_whole_home_and_room_only_preview_reuse_estimates(
        self,
    ) -> None:
        self.floor.pop("user_pmapv_id")
        (floor,) = await self.client.smart_maps(self.robot)
        table = await self.client.time_estimates(self.robot)
        self.reads.clear()
        home = await self.client.preview_cleaning(self.robot, estimates=table)
        self.assertEqual(home.estimated_minutes, 55)
        self.assertEqual(home.areas, ())
        room = await self.client.preview_cleaning(
            self.robot, [floor.room("Kitchen")], estimates=iter(table)
        )
        self.assertEqual(room.estimated_minutes, 8)
        missing = await self.client.preview_cleaning(self.robot, estimates=[])
        self.assertIsNone(missing.estimated_minutes)
        self.assertEqual(self.reads, [])

    async def test_map_estimates_are_separate_for_room_and_zone(self) -> None:
        assert "active_pmapv_details" in self.floor
        details = self.floor["active_pmapv_details"]
        assert "regions" in details
        details["regions"].append({"id": "5", "name": "Hall"})
        output = io.StringIO()
        with redirect_stdout(output):
            await _show(self.client, "maps", show_estimates=True)
        lines = output.getvalue().splitlines()
        (kitchen,) = [line for line in lines if "Kitchen" in line]
        self.assertIn("8 min", kitchen)
        self.assertIn("double pass 12 min", kitchen)
        self.assertNotIn("4 min", kitchen)
        self.assertIn("Table  4 min", output.getvalue())
        self.assertIn("Hall  unknown", output.getvalue())
        self.assertEqual(
            self.reads.count("/v1/robots/downstairs/time-estimates"), 1
        )
        self.assertNotIn("/v1/robots/upstairs/time-estimates", self.reads)

    async def test_map_json_keeps_room_and_zone_estimates_separate(
        self,
    ) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            await _show(
                self.client,
                "maps",
                show_estimates=True,
                json_output=True,
                robot_name="Downstairs",
            )
        good = {
            "confidence": "GOOD_CONFIDENCE",
            "passes": None,
            "operating_mode": None,
            "vacuum_power": None,
        }
        self.assertEqual(
            json.loads(output.getvalue())["maps"][0]["rooms"],
            [
                {
                    "name": "Kitchen",
                    "estimates": [
                        {**good, "minutes": 8},
                        {
                            **good,
                            "confidence": "PARTIAL_CONFIDENCE",
                            "minutes": 12,
                            "passes": "double",
                        },
                    ],
                }
            ],
        )
        self.assertEqual(
            json.loads(output.getvalue())["maps"][0]["zones"],
            [{"name": "Table", "estimates": [{**good, "minutes": 4}]}],
        )
        self.assertEqual(
            self.reads.count("/v1/robots/downstairs/time-estimates"), 1
        )

    async def test_invalid_targets_never_trigger_an_estimate_request(
        self,
    ) -> None:
        (floor,) = await self.client.smart_maps(self.robot)
        self.reads.clear()
        with self.assertRaises(ValueError):
            await self.client.preview_cleaning(self.robot, [])
        with self.assertRaises(ValueError):
            await self.client.preview_cleaning(
                self.other, [floor.room("Kitchen")]
            )
        with self.assertRaises(ValueError):
            await self.client.preview_cleaning(self.robot, ordered=True)
        self.assertEqual(self.reads, [])
