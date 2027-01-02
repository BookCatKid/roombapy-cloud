"""Behavioral cases for per-revision room and zone history."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from zipfile import ZipFile

import httpx2

from roombapy_cloud import AreaHistory, RoombaCloudClient, VisitStatus
from roombapy_cloud.missions import (
    HistoryRecord,
    TimelineEventFields,
    VisitFields,
    parse_mission_history,
)
from tests.fixtures import MISSION

APK = Path(__file__).resolve().parents[1] / ".local/android/home.apk"


class AreaHistories(unittest.TestCase):
    def test_each_report_counts_once_per_area_without_losing_repeats(
        self,
    ) -> None:
        room: VisitFields = {"pmapId": "floor", "pmapvId": "v", "rid": "3"}
        zone: VisitFields = {"pmapId": "floor", "pmapvId": "v", "zid": "3"}
        events: list[TimelineEventFields] = [
            {
                "ts": 50,
                "ets": 110,
                "type": "room",
                "room": {**room, "status": 2},
            },
            {
                "ts": 0,
                "ets": 60,
                "type": "room",
                "room": {**room, "status": 0},
            },
            {
                "ts": 20,
                "ets": 80,
                "type": "zone",
                "zone": {**zone, "status": 1},
            },
            {"ts": 30, "ets": 50, "type": "pause"},
            {"ts": 40, "ets": 55, "type": "charge"},
        ]
        later: list[TimelineEventFields] = [
            {
                "ts": 210,
                "ets": 210,
                "type": "room",
                "room": {**room, "status": 7},
            },
            {
                "ts": 211,
                "ets": 211,
                "type": "room",
                "room": {**room, "status": 4},
            },
            {
                "ts": 212,
                "ets": 212,
                "type": "room",
                "room": {**room, "status": 94},
            },
        ]
        reports = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                },
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": 200,
                    "timeline": {"finEvents": later},
                },
            ],
            robot_id="unit",
        )
        result = AreaHistory.from_missions(iter(reports))
        self.assertEqual(result.report_count, 2)
        self.assertEqual(result.missing_timelines, 0)
        (kitchen,) = result.rooms
        (table,) = result.zones
        self.assertEqual(kitchen.report_count, 2)
        self.assertEqual(len(kitchen.visits), 5)
        for status in (*VisitStatus, None):
            self.assertEqual(kitchen.count(status), 1)
        self.assertEqual(
            kitchen.last_completed_at, datetime.fromtimestamp(60, UTC)
        )
        self.assertEqual(kitchen.net_visit_time, timedelta(seconds=85))
        self.assertEqual(table.net_visit_time, timedelta(seconds=35))
        self.assertEqual(result.net_visit_time, timedelta(seconds=85))
        (floor,) = result.floors
        self.assertEqual(floor.report_count, 2)
        self.assertEqual(floor.areas, (kitchen, table))
        self.assertEqual(floor.net_visit_time, timedelta(seconds=85))

    def test_revision_scope_duplicates_and_robot_ownership(self) -> None:
        def record(version: str) -> HistoryRecord:
            return {
                **MISSION,
                "nMssn": 7,
                "startTime": 1,
                "timeline": {
                    "finEvents": [
                        {
                            "ts": 1,
                            "ets": 5,
                            "type": "room",
                            "room": {
                                "pmapId": "a",
                                "pmapvId": version,
                                "rid": "1",
                            },
                        }
                    ]
                },
            }

        rows = [record("first"), record("second"), record("first")]
        reports = parse_mission_history(rows, robot_id="one")
        result = AreaHistory.from_missions(reports)
        self.assertEqual(
            {r.version.version_id: r.report_count for r in result.rooms},
            {"first": 2, "second": 1},
        )
        self.assertEqual(result.net_visit_time, timedelta(seconds=12))
        self.assertEqual(
            {f.version.version_id: f.report_count for f in result.floors},
            {"first": 2, "second": 1},
        )
        self.assertEqual(
            {f.version.version_id: f.net_visit_time for f in result.floors},
            {"first": timedelta(seconds=8), "second": timedelta(seconds=4)},
        )
        self.assertTrue(all(r.last_completed_at is None for r in result.rooms))
        with self.assertRaises(ValueError):
            AreaHistory.from_missions(
                [*reports, *parse_mission_history(rows, robot_id="two")]
            )

    def test_absent_timeline_and_empty_timeline_are_distinct(self) -> None:
        reports = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": []},
                },
                {**MISSION, "nMssn": 2, "startTime": 100},
            ]
        )
        result = AreaHistory.from_missions(reports)
        self.assertEqual(result.missing_timelines, 1)
        self.assertIsNone(result.net_visit_time)
        self.assertEqual(result.areas, ())
        self.assertEqual(result.floors, ())
        self.assertEqual(
            AreaHistory.from_missions(reports[:1]).net_visit_time, timedelta()
        )

    @unittest.skipUnless(
        APK.exists(), "Requires Classic Android simulator data"
    )
    def test_official_android_history_windows(self) -> None:
        with ZipFile(APK) as apk:
            for family, missing, areas, complete, errors, upcoming in (
                ("base", 56, 0, 0, 0, 0),
                ("lewis", 0, 5, 90, 8, 10),
                ("san_marino", 20, 0, 0, 0, 0),
                ("ruby", 0, 14, 60, 2, 0),
                ("sapphire", 0, 14, 60, 2, 0),
                ("topaz", 0, 14, 60, 2, 0),
            ):
                with self.subTest(family=family):
                    data = cast(
                        "dict[str, dict[str, object]]",
                        json.loads(
                            apk.read(
                                f"res/raw/{family}_pmap_umf_responses.json"
                            )
                        ),
                    )
                    jobs = parse_mission_history(
                        cast(
                            "list[HistoryRecord]",
                            data["GetMissionHistory"]["responseBody"],
                        )
                    )
                    result = AreaHistory.from_missions(jobs)
                    self.assertEqual(result.missing_timelines, missing)
                    self.assertEqual(len(result.areas), areas)
                    for status, count in (
                        (VisitStatus.COMPLETE, complete),
                        (VisitStatus.ERROR, errors),
                        (VisitStatus.UPCOMING, upcoming),
                    ):
                        self.assertEqual(
                            sum(a.count(status) for a in result.areas), count
                        )


class ClientHistory(unittest.IsolatedAsyncioTestCase):
    async def test_current_names_and_scope_without_extra_requests(
        self,
    ) -> None:
        data = cast(
            "dict[str, object]",
            json.loads(
                (
                    Path(__file__).parents[1] / "examples" / "responses.json"
                ).read_text()
            ),
        )
        paths: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path not in ("/accounts.login", "/v2/login"):
                self.assertEqual(request.method, "GET")
            if request.url.path.endswith("/missionhistory"):
                self.assertEqual(request.url.params["maxReports"], "5")
            paths.append(request.url.path)
            return httpx2.Response(200, json=data[request.url.path])

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient(
                "demo@example.org", "offline", http=http
            ) as client,
        ):
            robot, other = await client.robots()
            summary = await client.area_history(
                robot, limit=5, resolve_names=True
            )
            self.assertEqual(summary.rooms[0].name, "Kitchen")
            self.assertEqual(summary.zones[0].name, "Table")
            self.assertEqual(
                summary.rooms[0].net_visit_time, timedelta(minutes=8)
            )
            self.assertIn("Kitchen", repr(summary))
            self.assertEqual(summary.net_visit_time, timedelta(minutes=12))
            missing = await client.area_history(
                other, limit=5, resolve_names=True
            )
            self.assertEqual(missing.missing_timelines, 1)
            self.assertNotIn("/v1/upstairs/pmaps", paths)
            self.assertEqual(paths.count("/v1/downstairs/pmaps"), 1)
