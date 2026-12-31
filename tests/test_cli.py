"""Read-only CLI using synthetic HTTP responses."""

import io
import json
import unittest
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import patch

import httpx

from roombapy_cloud.cli import main
from tests.fixtures import MISSION_STATUS, notification_event

if TYPE_CHECKING:
    from roombapy_cloud.maintenance import MaintenanceCatalog, PartsResponse
    from roombapy_cloud.missions import HistoryRecord


class CommandLine(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.queries: list[httpx.QueryParams]

    def run_command(
        self,
        command: str,
        *args: str,
        robots: Mapping[str, object] | None = None,
        shadows: Mapping[str, Mapping[str, object]] | None = None,
    ) -> tuple[list[str], str]:
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        responses = cast("dict[str, object]", json.loads(path.read_text()))
        row = cast(
            "list[HistoryRecord]", responses["/v1/upstairs/missionhistory"]
        )[0]
        start = row.pop("startTime")
        assert type(start) is int
        row["timestamp"] = start
        responses["/v1/user/favorites"] = [
            {
                "favorite_id": "private-key",
                "name": "Morning",
                "commanddefs": [
                    {
                        "command": "start",
                        "robot_id": "downstairs",
                        "pmap_id": "floor",
                        "pmapv_id": "revision",
                        "regions": [
                            {"type": "zid", "region_id": "3"},
                            {"type": "rid", "region_id": "3"},
                        ],
                    },
                    {
                        "command": "start",
                        "robot_id": "upstairs",
                        "select_all": True,
                    },
                ],
            }
        ]
        for robot, sku in (("downstairs", "i710020"), ("upstairs", "R980020")):
            responses[f"/v2/en/GB/{sku}/parts"] = {
                "parts": [
                    {
                        "part_id": "filter",
                        "part_name": "Filter",
                        "image": "private",
                        "guide_url": "private",
                    }
                ]
            }
            responses[f"/v1/robots/{robot}/parts"] = {
                "parts": [
                    {
                        "part_id": "filter",
                        "count_type": "minutes",
                        "counter": 0,
                    }
                ]
            }
        counts = cast(
            "PartsResponse", responses["/v1/robots/downstairs/parts"]
        )
        counts["parts"].extend(
            [
                {
                    "part_id": "brush",
                    "counter": 75,
                    "count_type": "minutes",
                    "count_remaining": 0,
                },
                {"part_id": "other", "counter": 81, "count_type": "missions"},
            ]
        )
        catalog = cast(
            "MaintenanceCatalog", responses["/v2/en/GB/i710020/parts"]
        )
        catalog["parts"].append(
            {
                "part_id": "brush",
                "part_name": "Brush",
                "image": "private",
                "guide_url": "private",
            }
        )
        if robots is not None:
            login = cast("dict[str, object]", responses["/v2/login"])
            login["robots"] = robots
        if shadows is not None:
            for robot, reported in shadows.items():
                responses[f"/v1/{robot}/team/status"] = {
                    "shadow": {
                        "timestamp": 18001,
                        "state": {"reported": reported},
                    }
                }
        responses["/v1/robots/downstairs/timeline"] = {
            "events": [
                {**notification_event(), "robot_id": "downstairs"},
                {
                    **notification_event("Future", 2),
                    "robot_id": "downstairs",
                    "event_id": "private-next",
                },
            ]
        }
        responses["/v1/robots/upstairs/timeline"] = {"events": []}
        self.queries = []
        paths: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path.endswith("/missionhistory"):
                self.queries.append(request.url.params)
            return httpx.Response(200, json=responses[request.url.path])

        http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        output = io.StringIO()
        with (
            patch("sys.argv", ["roombapy-cloud", command, *args]),
            patch("builtins.input", return_value="user@example.org"),
            patch("roombapy_cloud.cli.getpass", return_value="private"),
            patch(
                "roombapy_cloud.roomba.httpx.AsyncClient", return_value=http
            ),
            redirect_stdout(output),
        ):
            main()
        self.assertTrue(http.is_closed)
        self.assertNotIn("private", output.getvalue())
        return paths, output.getvalue()

    def test_robots_needs_no_history_requests(self):
        paths, result = self.run_command("robots")
        self.assertEqual(
            paths, ["/v1/discover/endpoints", "/accounts.login", "/v2/login"]
        )
        self.assertEqual(
            result.splitlines(), ["Downstairs i710020", "Upstairs R980020"]
        )

    def test_select_robot_does_not_fetch_other_robot_history(self):
        paths, result = self.run_command("history", "--robot", "Downstairs")
        self.assertIn("Downstairs i710020", result)
        self.assertNotIn("Upstairs", result)
        self.assertIn("/v1/downstairs/missionhistory", paths)
        self.assertNotIn("/v1/upstairs/missionhistory", paths)

    def test_teams_list_confirmed_roles_without_device_requests(self):
        robots = {
            name: {"sku": sku, "password": "dummy", "name": name, "cap": cap}
            for name, sku, cap in (
                ("Vac", "i710020", {"team": 1}),
                ("Mop", "m610020", {"team": 1}),
                ("Combo", "c710020", {"team": 1}),
                ("Second", "c910020", {"team": 1}),
                ("Unknown", "j710020", {}),
                ("Disabled", "m610020", {"team": 0}),
            )
        }
        paths, result = self.run_command("teams", robots=robots)
        self.assertEqual(
            paths, ["/v1/discover/endpoints", "/accounts.login", "/v2/login"]
        )
        self.assertCountEqual(
            result.splitlines(),
            [
                "Vacuum  Vac  then mop  Mop",
                "Vacuum  Vac  then mop  Combo",
                "Vacuum  Vac  then mop  Second",
                "Vacuum  Combo  then mop  Mop",
                "Vacuum  Combo  then mop  Second",
                "Vacuum  Second  then mop  Mop",
                "Vacuum  Second  then mop  Combo",
            ],
        )
        _, empty = self.run_command("teams")
        self.assertIn("No confirmed vacuum and mop pairs", empty)

    def test_team_status_reads_each_partner_once_and_distinguishes_stale_events(
        self,
    ):
        robots = {
            name: {
                "sku": sku,
                "password": "dummy",
                "name": name,
                "cap": {"team": 1},
                "svcDeplId": "demo",
            }
            for name, sku in (
                ("vac", "i710020"),
                ("mop", "m610020"),
                ("combo", "c710020"),
            )
        }
        paths, result = self.run_command(
            "teams",
            "--status",
            robots=robots,
            shadows={
                "vac": {
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "cycle": "none",
                        "notReady": 0,
                    },
                    "connected": True,
                    "teaming": {
                        "teamId": "private-vac",
                        "state": "InProgress",
                        "ts": 0,
                    },
                },
                "mop": {
                    "connected": False,
                    "teaming": {
                        "teamId": "private-mop",
                        "state": "InProgress",
                        "ts": 1,
                    },
                },
                "combo": {},
            },
        )
        self.assertCountEqual(
            paths[3:], [f"/v1/{robot}/team/status" for robot in robots]
        )
        self.assertIn("Primary idle and ready  yes", result)
        self.assertIn("Primary idle and ready  unknown", result)
        self.assertIn("Connected  no", result)
        self.assertIn("Connected  unknown", result)
        self.assertIn("Matching team IDs  no", result)
        self.assertIn("Matching team IDs  unknown", result)
        self.assertIn(
            "1970-01-01T00:00:00+00:00  Active at snapshot  no", result
        )
        self.assertIn(
            "1970-01-01T00:00:01+00:00  Active at snapshot  yes", result
        )

    def test_team_history_shows_unstarted_mop_and_primary_duration(self):
        paths, result = self.run_command(
            "teams", "--history", "Downstairs", "--limit", "5"
        )
        self.assertIn("Failure  unknown", result)
        self.assertIn("SecondaryNoComms", result)
        self.assertIn("Vacuum  Downstairs", result)
        self.assertIn("12 min", result)
        self.assertIn("Mop  unavailable", result)
        self.assertIn("No mission reference", result)
        self.assertEqual(self.queries[0]["maxReports"], "5")
        self.assertNotIn("/v1/upstairs/missionhistory", paths)

    def test_capabilities_use_account_data_and_distinguish_unknown(self):
        paths, result = self.run_command("capabilities")
        self.assertEqual(
            paths, ["/v1/discover/endpoints", "/accounts.login", "/v2/login"]
        )
        self.assertIn("Persistent maps  yes", result)
        self.assertIn("Persistent maps  no", result)
        self.assertIn("Multiple starts per day  no", result)
        self.assertIn("Smart Clean  unknown", result)
        self.assertIn("Default pass choices  single, double", result)
        self.assertIn("Per-run pass choices  unknown", result)

    def test_map_names_and_unknown_support(self):
        paths, result = self.run_command("maps")
        self.assertIn("Rooms  Kitchen", result)
        self.assertIn("Zones  Table", result)
        self.assertNotIn("/v1/upstairs/pmaps", paths)

    def test_account_favorites_are_listed_once(self):
        paths, result = self.run_command("favorites")
        self.assertEqual(result.strip(), "Morning")
        self.assertEqual(paths.count("/v1/user/favorites"), 1)

    def test_favorite_areas_are_grouped_by_robot(self):
        paths, result = self.run_command("favorites", "--areas")
        self.assertIn("Downstairs", result)
        self.assertIn("Zone  Table", result)
        self.assertIn("Room  Kitchen", result)
        self.assertIn("Upstairs", result)
        self.assertIn("Whole home", result)
        self.assertEqual(paths.count("/v1/downstairs/pmaps"), 1)
        self.assertNotIn("/v1/upstairs/pmaps", paths)

    def test_history_areas_show_net_time_and_missing_visits(self):
        _, result = self.run_command("history", "--areas", "--limit", "5")
        self.assertIn("Room  Kitchen  0:08:00", result)
        self.assertIn("Zone  Table  0:04:00", result)
        self.assertIn("No visit timeline reported", result)

    def test_history_summary_separates_areas_and_missing_timelines(self):
        _, result = self.run_command(
            "history", "--area-summary", "--limit", "5"
        )
        self.assertIn("Reports 1  Missing timelines 0", result)
        self.assertIn("Room  Kitchen  0:08:00  1 complete", result)
        self.assertIn("Zone  Table  0:04:00  1 complete", result)
        self.assertIn("Reports 1  Missing timelines 1", result)
        self.assertEqual([q["maxReports"] for q in self.queries], ["5", "5"])

    def test_dock_history_preserves_unknown_lifetime(self):
        paths, result = self.run_command(
            "dock-history", "--robot", "Downstairs"
        )
        self.assertEqual(paths.count("/v1/evachistory"), 1)
        self.assertIn("Lifetime evacuations unknown", result)
        self.assertIn("2023-11-14T22:27:20+00:00", result)
        self.assertIn("Mission 42  Bin full no", result)

    def test_notifications_show_state_without_private_payload(self):
        paths, result = self.run_command("notifications")
        self.assertEqual(paths.count("/v1/robots/downstairs/timeline"), 1)
        self.assertIn(
            "1970-01-01T00:01:00+00:00  Notification  unread", result
        )
        self.assertIn("Future  read", result)
        self.assertIn("No notifications reported", result)

    def test_maintenance_uses_country_override_and_zero_counter(self):
        _, result = self.run_command("maintenance", "--country", "gb")
        self.assertEqual(result.count("Filter  excellent"), 2)

    def test_maintenance_alerts_include_unknown_and_zero_remaining(self):
        paths, result = self.run_command(
            "maintenance", "--alerts", "--country", "gb"
        )
        self.assertIn("Brush  robot  counter 75  remaining 0 minutes", result)
        self.assertIn(
            "Unlisted part  unknown location  counter 81  remaining unknown",
            result,
        )
        self.assertIn("No critical counters reported", result)
        self.assertNotIn("Filter", result)
        self.assertNotIn("/v2/en/GB/R980020/parts", paths)

    def test_invalid_limits_fail_before_sign_in(self):
        for command, limit in (
            ("robots", "2"),
            ("history", "0"),
            ("history", "all"),
        ):
            with (
                patch(
                    "sys.argv", ["roombapy-cloud", command, "--limit", limit]
                ),
                patch("builtins.input", side_effect=AssertionError),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as caught,
            ):
                main()
            self.assertEqual(caught.exception.code, 2)

    def test_history_limit_selects_each_service_window(self):
        for limit, count, age in (
            ("1", "1", None),
            ("5", "5", None),
            ("100", "100", None),
            ("past_year", None, "365"),
            ("app_default", None, None),
        ):
            self.run_command("history", "--limit", limit)
            self.assertEqual(len(self.queries), 2)
            for query in self.queries:
                self.assertEqual(query.get("maxReports"), count)
                self.assertEqual(query.get("maxAge"), age)

    def test_history_includes_zero_cleaning_minutes(self):
        _, result = self.run_command("history")
        self.assertIn("  12 min", result)
        self.assertIn("unknown start  0 min", result)
