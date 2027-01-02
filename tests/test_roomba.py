"""Public account lifecycle using synthetic Classic responses."""

import asyncio
import json
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx2

from roombapy_cloud import (
    Cleaning,
    CloudResponseError,
    MapVersion,
    Room,
    RoombaCloudAuthError,
    RoombaCloudClient,
    RoombaCloudConnectionError,
    RoombaCloudError,
    RoombaCloudServiceError,
    TeamingTime,
    Zone,
)
from roombapy_cloud.docks import DockState
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.missions import PolygonTarget
from roombapy_cloud.teaming import TeamingStatus
from tests.assertions import present
from tests.fixtures import MISSION

if TYPE_CHECKING:
    from roombapy_cloud.account import LoginPayload
    from roombapy_cloud.commands import CommandPayload
    from roombapy_cloud.docks import DockHistoryRecord
    from roombapy_cloud.maps import MapRecord
    from roombapy_cloud.missions import HistoryRecord
    from roombapy_cloud.teaming import TeamMissionResponse


class CloudAccount(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.paths: list[str]
        self.responses: dict[str, object]

    @override
    def setUp(self) -> None:
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        self.responses = cast(
            "dict[str, object]", json.loads(path.read_text())
        )
        self.paths = []

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        self.paths.append(request.url.path)
        if request.url.path == "/accounts.login":
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "accounts.us1.gigya.com")
            self.assertFalse(request.url.query)
            self.assertEqual(
                parse_qs(request.content.decode()),
                {
                    "loginID": ["me@example.org"],
                    "password": ["p+&="],
                    "apiKey": ["demo"],
                    "format": ["json"],
                },
            )
        else:
            self.assertNotIn(b"me@example.org", request.content)
            self.assertNotIn(b"p+&=", request.content)
        if request.url.path == "/v1/evachistory":
            self.assertEqual(
                request.url.query, b"robotId=downstairs&maxAge=90"
            )
        if request.url.path.endswith(
            ("/missionhistory", "/pmaps", "/evachistory", "/team/report")
        ):
            self.assertIn("authorization", request.headers)
        return httpx2.Response(200, json=self.responses[request.url.path])

    async def test_identity_timestamp_as_decimal_text(self):
        identity = cast("dict[str, object]", self.responses["/accounts.login"])
        identity["signatureTimestamp"] = "1700000000"

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path == "/v2/login":
                self.assertEqual(
                    json.loads(request.content)["gigya"]["timestamp"],
                    "1700000000",
                )
            return self.respond(request)

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            async with RoombaCloudClient(
                "me@example.org", "p+&=", http=http
            ) as client:
                self.assertEqual(len(await client.robots()), 2)
            for invalid in ("", " 123", "1.2", "\uff11\uff12", True, None):
                identity["signatureTimestamp"] = invalid
                with self.assertRaises(RoombaCloudServiceError):
                    await RoombaCloudClient(
                        "me@example.org", "p+&=", http=http
                    ).connect()

    async def test_two_argument_client_reads_both_histories_and_closes(self):
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(self.respond))
        with patch(
            "roombapy_cloud.roomba.httpx2.AsyncClient", return_value=http
        ):
            async with RoombaCloudClient("me@example.org", "p+&=") as client:
                self.assertTrue(client.connected)
                results: list[tuple[str | None, float | None, int]] = []
                for robot in await client.robots():
                    results.extend(
                        (
                            robot.name,
                            mission.started_at.timestamp()
                            if mission.started_at is not None
                            else None,
                            mission.cleaning_minutes,
                        )
                        for mission in await client.mission_history(robot)
                    )
                self.assertEqual(
                    results,
                    [
                        ("Downstairs", 1700000000, 12),
                        ("Upstairs", 1700000000, 0),
                    ],
                )
            self.assertFalse(client.connected)
            self.assertTrue(http.is_closed)
            with self.assertRaises(RoombaCloudConnectionError):
                await client.robots()

    async def test_household_history_uses_account_robots(
        self,
    ) -> None:
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            history = await client.household_history(limit=1)
        self.assertFalse(history.partial)
        self.assertEqual(
            [
                (
                    entry.robot.name,
                    entry.mission.number,
                    entry.mission.reported_at.timestamp(),
                )
                for entry in history.missions
            ],
            [
                ("Downstairs", 42, 1700000840),
                ("Upstairs", 7, 1700000000),
            ],
        )

    async def test_name_resolution_fetches_only_when_required(self) -> None:
        self.responses["/v1/downstairs/pmaps"] = [
            {
                "pmap_id": "main",
                "active_pmapv_id": "rev-main",
                "active_pmapv_details": {
                    "map_header": {"name": "Main"},
                    "regions": [{"id": "3", "name": "Kitchen"}],
                    "zones": [{"id": "3", "name": "Table"}],
                },
            },
            {
                "pmap_id": "upper",
                "active_pmapv_id": "rev-upper",
                "active_pmapv_details": {
                    "map_header": {"name": "Upper"},
                    "regions": [
                        {"id": "4", "name": "Kitchen"},
                        {"id": "5", "name": "Hall"},
                    ],
                    "zones": [{"id": "4", "name": "Table"}],
                },
            },
        ]
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            robot, _ = await client.robots()
            self.paths.clear()
            self.assertIs(await client.resolve_robot("Downstairs"), robot)
            self.assertEqual(self.paths, [])

            upper = await client.resolve_floor(robot, "Upper")
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            self.assertEqual(upper.name, "Upper")
            self.paths.clear()
            self.assertEqual(
                await client.resolve_floor(
                    robot, "Upper", smart_maps=(upper,)
                ),
                upper,
            )
            self.assertEqual(self.paths, [])

            self.paths.clear()
            room = await client.resolve_room(robot, "Kitchen", floor=upper)
            self.assertEqual(room, Room(upper, "4"))
            self.assertEqual(self.paths, [])
            self.assertEqual(
                await client.resolve_room(robot, "Kitchen", floor="Upper"),
                Room(upper, "4"),
            )
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            self.paths.clear()
            self.assertEqual(
                await client.resolve_room(robot, "Hall", smart_maps=(upper,)),
                Room(upper, "5"),
            )
            self.assertEqual(self.paths, [])

            self.paths.clear()
            zone = await client.resolve_zone(robot, "Table", floor=upper)
            self.assertEqual(zone, Zone(upper, "4"))
            self.assertEqual(self.paths, [])
            main_zone = await client.resolve_zone(robot, "Table", floor="Main")
            self.assertEqual(main_zone.area_id, "3")
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

    async def test_shared_revision_resolves_once_for_history_and_selection(
        self,
    ) -> None:
        # Both participants return the same floor from their own map list.
        floor = {
            "pmap_id": "floor",
            "active_pmapv_id": "revision",
            "robot_ids": ["downstairs", "upstairs"],
            "active_pmapv_details": {
                "map_header": {"name": "Main"},
                "regions": [{"id": "3", "name": "Kitchen"}],
                "zones": [{"id": "3", "name": "Table"}],
            },
        }

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/pmaps"):
                self.paths.append(request.url.path)
                return httpx2.Response(200, json=[floor])
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, partner = await client.robots()
            (first,) = await client.smart_maps(vacuum)
            (second,) = await client.smart_maps(partner)
            maps = (first, second)
            self.paths.clear()
            (mission,) = await client.mission_history(
                vacuum, smart_maps=iter(maps)
            )
            (room_visit,) = present(mission.room_visits)
            (zone_visit,) = present(mission.zone_visits)
            self.assertEqual(room_visit.name, "Kitchen")
            self.assertEqual(zone_visit.name, "Table")
            main = await client.resolve_floor(vacuum, "Main", smart_maps=maps)
            room = await client.resolve_room(
                vacuum, "Kitchen", smart_maps=maps
            )
            zone = await client.resolve_zone(vacuum, "Table", smart_maps=maps)
            self.assertIs(main, first)
            self.assertIs(
                await client.resolve_floor(partner, "Main", smart_maps=maps),
                second,
            )
            self.assertIs(
                await client.resolve_floor(
                    vacuum, "Main", smart_maps=reversed(maps)
                ),
                first,
            )
            cleaning = Cleaning.for_areas(vacuum, [room, second.zone("Table")])
            self.assertEqual(
                [target.name for target in cleaning.targets],
                ["Kitchen", "Table"],
            )
            self.assertEqual(room, Room(main, "3"))
            self.assertEqual(zone, Zone(main, "3"))
            self.assertEqual(self.paths, ["/v1/downstairs/missionhistory"])

    async def test_teaming_names_are_scoped_to_the_two_robots(self) -> None:
        # Constructed recurring actions with overlapping map, room and zone IDs.
        self.responses["/v1/upstairs/team"] = {
            "teaming": {
                "secondary": [
                    {
                        "primary_robot_id": "downstairs",
                        "teaming_type": "everytime",
                        "teaming_enable": "true",
                        "everytime_data": {
                            "teaming_time": "post_mission",
                            "triggers": [
                                {
                                    "pmap_id": "floor",
                                    "type": "rid",
                                    "rid": "3",
                                },
                                {
                                    "pmap_id": "floor",
                                    "type": "zid",
                                    "zid": "3",
                                },
                            ],
                            "cmd": {
                                "command": "start",
                                "pmap_id": "floor",
                                "regions": [{"type": "rid", "region_id": "3"}],
                            },
                        },
                    }
                ]
            },
        }
        self.responses["/v1/upstairs/pmaps"] = [
            {
                "pmap_id": "floor",
                "active_pmapv_id": "upstairs-revision",
                "active_pmapv_details": {
                    "regions": [{"id": "3", "name": "Hall"}]
                },
            }
        ]
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            primary, secondary = await client.robots()
            floors = await client.smart_maps(primary)
            floors.extend(await client.smart_maps(secondary))
            self.paths.clear()
            (action,) = await client.teaming_configurations(
                secondary, smart_maps=iter(floors)
            )
            self.assertEqual(self.paths, ["/v1/upstairs/team"])
            self.assertIs(action.timing, TeamingTime.POST_MISSION)
            room, zone = present(action.triggers)
            self.assertEqual((room.name, zone.name), ("Kitchen", "Table"))
            (target,) = present(action.secondary_command.targets)
            self.assertEqual(target.name, "Hall")
            self.paths.clear()
            (resolved,) = await client.teaming_configurations(
                secondary, resolve_names=True
            )
            self.assertEqual(
                self.paths, ["/v1/upstairs/team", "/v1/downstairs/pmaps"]
            )
            self.assertEqual(
                [t.name for t in present(resolved.triggers)],
                ["Kitchen", "Table"],
            )
            (unmapped,) = present(resolved.secondary_command.targets)
            self.assertIsNone(unmapped.name)

    async def test_team_favorite_resolves_a_map_reported_by_both_robots(
        self,
    ) -> None:
        floor = cast(
            "list[MapRecord]", self.responses["/v1/downstairs/pmaps"]
        )[0]
        floor["robot_ids"] = ["downstairs", "upstairs"]
        self.responses["/v1/upstairs/pmaps"] = [floor]
        cast("LoginPayload", self.responses["/v2/login"])["robots"][
            "upstairs"
        ].update(sku="m610020", cap={"maps": 3, "pmaps": 9})
        self.responses["/v1/user/favorites"] = [
            {
                "favorite_id": "pair",
                "commanddefs": [
                    {
                        "command": "start",
                        "robot_id": robot,
                        "pmap_id": "floor",
                        "pmapv_id": "revision",
                        "regions": [{"region_id": "3", "type": kind}],
                    }
                    for robot, kind in (
                        ("downstairs", "rid"),
                        ("upstairs", "zid"),
                    )
                ],
            }
        ]
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            (favorite,) = await client.favorites(resolve_names=True)
            self.assertEqual(
                [
                    t.name
                    for cmd in favorite.commands
                    for t in cmd.targets or ()
                ],
                ["Kitchen", "Table"],
            )

    async def test_favorite_names_fetch_each_targeted_robot_once(self) -> None:
        path = "/v1/downstairs/pmaps"
        cast("list[MapRecord]", self.responses[path])[0]["user_pmapv_id"] = (
            "edited"
        )
        command: CommandPayload = {
            "command": "start",
            "robot_id": "downstairs",
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "regions": [
                {"region_id": "3", "type": "rid"},
                {"region_id": "3", "type": "zid"},
            ],
        }
        self.responses["/v1/user/favorites"] = [
            {"favorite_id": "one", "commanddefs": [command]},
            {
                "favorite_id": "two",
                "commanddefs": [{**command, "user_pmapv_id": "old"}],
            },
            {
                "favorite_id": "whole",
                "commanddefs": [
                    {
                        "command": "start",
                        "robot_id": "upstairs",
                        "select_all": True,
                    }
                ],
            },
            {
                "favorite_id": "removed",
                "deleted": True,
                "commanddefs": [{**command, "robot_id": "upstairs"}],
            },
        ]
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            await client.favorites()
            await client.favorites(resolve_names=True, smart_maps=[])
            self.assertNotIn(path, self.paths)
            current, stale, whole = await client.favorites(resolve_names=True)
            self.assertEqual(
                [t.name for t in current.commands[0].targets or ()],
                ["Kitchen", "Table"],
            )
            self.assertEqual(
                [t.name for t in stale.commands[0].targets or ()], [None, None]
            )
            self.assertIsNone(whole.commands[0].targets)
            self.assertEqual(self.paths.count(path), 1)
            self.assertNotIn("/v1/upstairs/pmaps", self.paths)

    async def test_history_resolves_both_area_types_for_matching_versions(
        self,
    ):
        floor = cast(
            "list[MapRecord]", self.responses["/v1/downstairs/pmaps"]
        )[0]
        assert "active_pmapv_details" in floor
        details = floor["active_pmapv_details"]
        assert "regions" in details and "zones" in details
        details["regions"][0]["policies"] = {
            "odoa_mode": 0,
            "disabled_operating_modes": 4,
            "override_operating_modes": 0,
        }
        details["zones"][0]["policies"] = {
            "odoa_mode": 1,
            "disabled_operating_modes": 2,
            "override_operating_modes": 0,
        }
        rows = cast(
            "list[HistoryRecord]",
            self.responses["/v1/downstairs/missionhistory"],
        )
        rows.append(
            {
                **MISSION,
                "nMssn": 41,
                "startTime": 1,
                "timeline": {
                    "finEvents": [
                        {
                            "type": "room",
                            "ts": 1,
                            "ets": 2,
                            "room": {
                                "pmapId": "floor",
                                "pmapvId": "older",
                                "rid": "3",
                            },
                        }
                    ]
                },
            }
        )
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            downstairs, upstairs = await client.robots()
            current, old = await client.mission_history(
                downstairs, resolve_names=True
            )
            self.assertEqual(
                [visit.name for visit in present(current.visits)],
                ["Kitchen", "Table"],
            )
            room = present(current.room_visits)[0]
            zone = present(current.zone_visits)[0]
            self.assertFalse(present(room.area_policy).mopping_allowed)
            zone_policy = present(zone.area_policy)
            self.assertTrue(zone_policy.mopping_allowed)
            self.assertFalse(zone_policy.vacuuming_allowed)
            room_visits = present(old.room_visits)
            self.assertIsNone(room_visits[0].area_policy)
            self.assertIsNone(room_visits[0].name)
            self.assertEqual(room_visits[0].room_id, "3")
            await client.mission_history(upstairs, resolve_names=True)
            self.assertNotIn("/v1/upstairs/pmaps", self.paths)
            current, _ = await client.mission_history(
                downstairs, resolve_names=True, smart_maps=[]
            )
            self.assertIsNone(present(current.room_visits)[0].name)
            rows.clear()
            self.assertEqual(
                await client.mission_history(downstairs, resolve_names=True),
                [],
            )
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 1)

    async def test_history_loads_maps_only_for_resolvable_areas(self) -> None:
        rows: list[HistoryRecord] = [
            MISSION,
            {
                **MISSION,
                "nMssn": 1900,
                "cmd": {"command": "start", "select_all": True},
            },
        ]

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/missionhistory"):
                self.paths.append(request.url.path)
                return httpx2.Response(200, json=rows)
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            robot, _ = await client.robots()
            self.paths.clear()
            plain = await client.mission_history(robot, resolve_names=True)
            self.assertEqual([m.number for m in plain], [1901, 1900])
            self.assertEqual(self.paths, ["/v1/downstairs/missionhistory"])

            # A targeted request can be cancelled before the first visit.
            for number, kind in ((1899, "rid"), (1898, "zid")):
                rows.append(
                    {
                        **MISSION,
                        "nMssn": number,
                        "cmd": {
                            "command": "start",
                            "pmap_id": "floor",
                            "pmapv_id": "revision",
                            "regions": [{"type": kind, "region_id": "3"}],
                        },
                    }
                )
            self.paths.clear()
            named = await client.mission_history(robot, resolve_names=True)
            self.assertEqual(
                self.paths,
                ["/v1/downstairs/missionhistory", "/v1/downstairs/pmaps"],
            )
            self.assertEqual(
                [
                    present(present(m.command).targets)[0].name
                    for m in named[2:]
                ],
                ["Kitchen", "Table"],
            )
            self.assertTrue(all(m.visits is None for m in named))

    async def test_history_is_independent_of_optional_map_failures(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/pmaps"):
                return httpx2.Response(503)
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            robot, _ = await client.robots()
            with self.assertRaises(CloudResponseError) as caught:
                await client.mission_history(robot, resolve_names=True)
            self.assertEqual(caught.exception.status_code, 503)
            (mission,) = await client.mission_history(robot)
            self.assertEqual(mission.cleaning_minutes, 12)
            self.assertIsNone(present(mission.zone_visits)[0].name)

    async def test_team_history_joins_scoped_missions_and_preserves_ambiguity(
        self,
    ):
        cast("LoginPayload", self.responses["/v2/login"])["robots"][
            "upstairs"
        ].update(sku="m610020", cap={"team": 1})
        pair = {
            "team_id": "private-team",
            "primary_robot_id": "downstairs",
            "primary_nMssn": 42,
            "secondary_robot_id": "upstairs",
            "secondary_nMssn": 42,
            "teaming_state": "Success",
        }
        self.responses["/v1/upstairs/team/report"] = {
            "report": [
                pair,
                {**pair, "secondary_nMssn": 7},
                {**pair, "secondary_nMssn": 99},
                {
                    **pair,
                    "secondary_nMssn": -1,
                    "teaming_state": "Failure:SecondaryNoComms",
                },
                {**pair, "primary_robot_id": "removed"},
                {**pair, "primary_robot_id": "upstairs"},
                {**pair, "secondary_robot_id": "other"},
                pair,
            ]
        }
        cast(
            "list[HistoryRecord]",
            self.responses["/v1/upstairs/missionhistory"],
        ).extend(
            [
                {**MISSION, "nMssn": 42, "startTime": 1700003000, "runM": 0},
                {**MISSION, "nMssn": 7, "timestamp": 1700004000, "runM": 8},
            ]
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/missionhistory"):
                self.assertEqual(request.url.params["maxReports"], "5")
                self.assertNotIn("filterType", request.url.params)
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, mop = await client.robots()
            runs = await client.team_history(
                mop, limit=5, resolve_names=True, omit_quickly_cancelled=False
            )
        first, ambiguous, missing, failed, removed, same_robot, duplicate = (
            runs
        )
        self.assertEqual(first, duplicate)
        self.assertEqual(first.vacuum, vacuum)
        self.assertEqual(first.mop, mop)
        self.assertIs(first.report.status, TeamingStatus.SUCCESS)
        self.assertEqual(first.cleaning_minutes, 12)
        job = present(first.vacuum_missions)[0]
        self.assertEqual(present(job.room_visits)[0].name, "Kitchen")
        self.assertEqual(present(first.mop_missions)[0].cleaning_minutes, 0)
        self.assertEqual(
            [m.cleaning_minutes for m in present(ambiguous.mop_missions)],
            [8, 0],
        )
        self.assertEqual(missing.mop_missions, ())
        self.assertIsNone(failed.mop_missions)
        self.assertEqual(failed.mop, mop)
        self.assertIsNone(failed.report.secondary)
        self.assertIsNone(removed.vacuum)
        self.assertIsNone(removed.vacuum_missions)
        self.assertEqual(removed.mop, mop)
        for run in (ambiguous, missing, failed, removed, same_robot):
            self.assertIsNone(run.cleaning_minutes)
        self.assertIn("private-team", repr(runs))
        self.assertCountEqual(
            self.paths[3:],
            [
                "/v1/upstairs/team/report",
                "/v1/upstairs/missionhistory",
                "/v1/downstairs/missionhistory",
                "/v1/downstairs/pmaps",
            ],
        )

    async def test_team_history_skips_empty_windows_and_unstarted_partners(
        self,
    ):
        path = "/v1/downstairs/team/report"
        reports = cast("TeamMissionResponse", self.responses[path])["report"]
        reports[0].update(secondary_robot_id="upstairs", secondary_nMssn=-1)
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, mop = await client.robots()
            with self.assertRaises(ValueError):
                await client.team_history(vacuum, limit=0)
            (failed,) = await client.team_history(vacuum)
            self.assertEqual(failed.mop, mop)
            self.assertIsNone(failed.mop_missions)
            reports.clear()
            self.assertEqual(await client.team_history(vacuum), [])
        self.assertEqual(
            self.paths[3:], [path, "/v1/downstairs/missionhistory", path]
        )

    async def test_history_attaches_supported_reports_by_robot_and_number(
        self,
    ):
        dock_data = cast(
            "DockHistoryRecord", self.responses["/v1/evachistory"]
        )
        assert "EvacReports" in dock_data
        dock = dock_data["EvacReports"]
        dock.insert(0, {**dock[0], "robotId": "other", "state": 355})
        dock.append({**dock[1], "state": 360})
        teams = cast(
            "TeamMissionResponse", self.responses["/v1/downstairs/team/report"]
        )["report"]
        teams.insert(0, {**teams[0], "primary_robot_id": "other"})
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, legacy = await client.robots()
            (basic,) = await client.mission_history(vacuum)
            self.assertIsNone(basic.evacuation_reports)
            self.assertIsNone(basic.teaming_reports)
            (mission,) = await client.mission_history(
                vacuum, limit=1, include_reports=True, resolve_names=True
            )
            self.assertEqual(present(mission.room_visits)[0].name, "Kitchen")
            self.assertEqual(len(present(mission.evacuation_reports)), 2)
            self.assertIs(
                present(mission.fault).reason, DockState.COMMUNICATION_FAILURE
            )
            (report,) = present(mission.teaming_reports)
            self.assertIs(report.status, TeamingStatus.FAILURE)
            self.assertIsNone(report.secondary)
            (other,) = await client.mission_history(
                legacy, include_reports=True
            )
            self.assertIsNone(other.evacuation_reports)
            self.assertIsNone(other.teaming_reports)
            cast(
                "list[HistoryRecord]",
                self.responses["/v1/downstairs/missionhistory"],
            ).clear()
            self.assertEqual(
                await client.mission_history(vacuum, include_reports=True), []
            )
        self.assertEqual(self.paths.count("/v1/evachistory"), 1)
        self.assertEqual(self.paths.count("/v1/downstairs/team/report"), 1)

    async def test_mission_detail_reads_missing_data_without_history_reload(
        self,
    ):
        dock_data = cast(
            "DockHistoryRecord", self.responses["/v1/evachistory"]
        )
        assert "EvacReports" in dock_data
        dock = dock_data["EvacReports"]
        dock.insert(0, {**dock[0], "robotId": "other", "state": 355})
        dock.append({**dock[1], "state": 360})
        teams = cast(
            "TeamMissionResponse", self.responses["/v1/downstairs/team/report"]
        )["report"]
        teams.insert(0, {**teams[0], "primary_robot_id": "other"})
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            (mission,) = await client.mission_history(vacuum)
            self.paths.clear()
            detail = await client.mission_detail(
                vacuum, mission, resolve_names=True, include_reports=True
            )
            self.assertEqual(
                self.paths,
                [
                    "/v1/downstairs/pmaps",
                    "/v1/evachistory",
                    "/v1/downstairs/team/report",
                ],
            )
            self.assertEqual(
                [visit.name for visit in present(detail.visits)],
                ["Kitchen", "Table"],
            )
            self.assertEqual(
                [visit.status for visit in present(detail.visits)],
                [visit.status for visit in present(mission.visits)],
            )
            self.assertEqual(len(present(detail.evacuation_reports)), 2)
            self.assertIs(
                present(detail.fault).reason,
                DockState.COMMUNICATION_FAILURE,
            )
            (report,) = present(detail.teaming_reports)
            self.assertIs(report.status, TeamingStatus.FAILURE)
            self.assertIsNone(report.secondary)

            maps = await client.smart_maps(vacuum)
            docks = await client.dock_history(vacuum)
            team_reports = await client.teaming_reports(vacuum)
            self.paths.clear()
            reused = await client.mission_detail(
                vacuum,
                mission,
                resolve_names=True,
                include_reports=True,
                smart_maps=maps,
                dock_history=docks,
                teaming_reports=team_reports,
            )
            self.assertEqual(self.paths, [])
            self.assertEqual(reused, detail)
            supplied = await client.mission_detail(
                vacuum,
                mission,
                smart_maps=maps,
                dock_history=docks,
                teaming_reports=team_reports,
            )
            self.assertEqual(self.paths, [])
            self.assertEqual(supplied, detail)

    async def test_reuse_dock_window_for_history_and_detail(self) -> None:
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            dock = await client.dock_history(vacuum)
            (mission,) = await client.mission_history(
                vacuum, dock_history=dock
            )
            self.paths.clear()
            detail = await client.mission_detail(
                vacuum, mission, dock_history=dock
            )
            (report,) = present(detail.evacuation_reports)
            self.assertEqual(report.mission_number, 42)
            self.assertEqual(report.dock_sku, "4816446")
            self.assertIs(detail, mission)
            self.assertIs(dock.reports_for(detail), detail.evacuation_reports)
            self.assertEqual(self.paths, [])

    async def test_mission_detail_reuses_attached_reports(self) -> None:
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            (mission,) = await client.mission_history(
                vacuum, teaming_reports=()
            )
            self.paths.clear()
            detail = await client.mission_detail(
                vacuum, mission, include_reports=True
            )
            self.assertEqual(self.paths, ["/v1/evachistory"])
            self.assertEqual(detail.teaming_reports, ())
            (evacuation,) = present(detail.evacuation_reports)
            self.assertEqual(evacuation.mission_number, 42)

            self.paths.clear()
            named = await client.mission_detail(
                vacuum, detail, resolve_names=True, include_reports=True
            )
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            self.assertIs(named.evacuation_reports, detail.evacuation_reports)
            self.assertEqual(named.teaming_reports, ())
            self.assertEqual(
                [visit.name for visit in present(named.visits)],
                ["Kitchen", "Table"],
            )

            self.paths.clear()
            repeated = await client.mission_detail(
                vacuum, named, resolve_names="historical", include_reports=True
            )
            self.assertEqual(self.paths, [])
            self.assertIs(repeated, named)

            replacement = parse_smart_maps(
                [
                    {
                        "pmap_id": "floor",
                        "active_pmapv_id": "revision",
                        "active_pmapv_details": {
                            "regions": [{"id": "3", "name": "Pantry"}],
                            "zones": [{"id": "3", "name": "Desk"}],
                        },
                    }
                ],
                robot_id="downstairs",
            )
            renamed = await client.mission_detail(
                vacuum, named, resolve_names=True, smart_maps=iter(replacement)
            )
            self.assertEqual(
                [visit.name for visit in present(renamed.visits)],
                ["Pantry", "Desk"],
            )
            self.assertEqual(self.paths, [])

    async def test_mission_detail_names_travel_crossings_and_polygon_rooms(
        self,
    ) -> None:
        # Constructed overlap using the Classic region and polygon writers.
        version = {"pmapId": "floor", "pmapvId": "revision"}
        events = [
            {
                "type": "room",
                "ts": 1,
                "ets": 8,
                "room": {**version, "rid": "3"},
            },
            {
                "type": "travel",
                "ts": 2,
                "ets": 6,
                "travel": {**version, "dest": "zone", "zid": "3"},
            },
            {
                "type": "traversal",
                "ts": 3,
                "ets": 5,
                "traversal": {**version, "type": "region", "rid": "3"},
            },
            {
                "type": "poly",
                "ts": 6,
                "ets": 8,
                "poly": {**version, "rid": "3", "polyid": "1"},
            },
        ]

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/missionhistory"):
                return httpx2.Response(
                    200, json=[{**MISSION, "timeline": {"finEvents": events}}]
                )
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            (mission,) = await client.mission_history(vacuum)
            detail = await client.mission_detail(
                vacuum, mission, resolve_names=True
            )
            (trip,) = present(detail.intervals)
            (crossing,) = present(detail.room_traversals)
            (visit,) = present(detail.room_visits)
            (polygon,) = present(detail.target_visits)
            self.assertEqual(present(trip.travel).name, "Table")
            self.assertEqual(crossing.name, "Kitchen")
            self.assertIs(crossing.trip, trip)
            self.assertIs(visit.interruptions[0], trip)
            self.assertEqual(visit.name, "Kitchen")
            self.assertEqual(
                polygon.target,
                PolygonTarget(
                    MapVersion("floor", "revision"), "1", None, "3", "Kitchen"
                ),
            )
            self.paths.clear()
            _ = await client.mission_detail(vacuum, detail, resolve_names=True)
            self.assertEqual(self.paths, [])

    async def test_mission_detail_resolves_only_owned_command_targets(
        self,
    ) -> None:
        command: CommandPayload = {
            "command": "skip",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"type": "rid", "region_id": "3"}],
        }

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/missionhistory"):
                events = [
                    {
                        "type": "cmd",
                        "ts": 20,
                        "cmd": {**command, "robot_id": owner},
                    }
                    for owner in ("downstairs", "upstairs")
                ]
                return httpx2.Response(
                    200, json=[{**MISSION, "timeline": {"finEvents": events}}]
                )
            return self.respond(request)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            (mission,) = await client.mission_history(vacuum)
            self.paths.clear()
            named = await client.mission_detail(
                vacuum, mission, resolve_names=True
            )
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            ours, other = present(named.command_events)
            self.assertEqual(present(ours.command.targets)[0].name, "Kitchen")
            self.assertIsNone(present(other.command.targets)[0].name)
            self.paths.clear()
            _ = await client.mission_detail(vacuum, named, resolve_names=True)
            self.assertEqual(self.paths, [])

    async def test_supplied_windows_and_missing_collections_are_distinct(self):
        self.responses["/v1/evachistory"] = {"LifetimeData": []}
        self.responses["/v1/downstairs/team/report"] = {"report": []}
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            vacuum, _ = await client.robots()
            dock = await client.dock_history(vacuum)
            reports = await client.teaming_reports(vacuum)
            (mission,) = await client.mission_history(
                vacuum,
                include_reports=True,
                dock_history=dock,
                teaming_reports=reports,
            )
        self.assertIsNone(mission.evacuation_reported)
        self.assertEqual(mission.teaming_reports, ())
        self.assertEqual(self.paths.count("/v1/evachistory"), 1)
        self.assertEqual(self.paths.count("/v1/downstairs/team/report"), 1)

    async def test_secondary_robot_fetches_team_history_without_dock(self):
        mop = cast("LoginPayload", self.responses["/v2/login"])["robots"][
            "upstairs"
        ]
        mop.update(sku="m610820", cap={"team": 1})
        self.responses["/v1/upstairs/team/report"] = {
            "report": [
                {
                    "primary_robot_id": "downstairs",
                    "primary_nMssn": 42,
                    "secondary_robot_id": "upstairs",
                    "secondary_nMssn": 7,
                    "team_id": "demo-team",
                    "teaming_state": "Success",
                }
            ]
        }
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(self.respond)
            ) as http,
            RoombaCloudClient("me@example.org", "p+&=", http=http) as client,
        ):
            _, robot = await client.robots()
            (mission,) = await client.mission_history(
                robot, include_reports=True
            )
        (report,) = present(mission.teaming_reports)
        self.assertEqual(report.primary.number, 42)
        self.assertIsNone(mission.evacuation_reports)
        self.assertNotIn("/v1/evachistory", self.paths)

    async def test_concurrent_connect_and_reconnect_leave_injected_http_open(
        self,
    ):
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.respond)
        ) as http:
            client = RoombaCloudClient("me@example.org", "p+&=", http=http)
            await asyncio.gather(client.connect(), client.connect())
            await client.disconnect()
            await client.disconnect()
            async with client:
                self.assertEqual(len(await client.robots()), 2)
            self.assertFalse(http.is_closed)
            self.assertEqual(
                self.paths,
                ["/v1/discover/endpoints", "/accounts.login", "/v2/login"] * 2,
            )

    async def test_login_error_closes_owned_transport_and_redacts_response(
        self,
    ):
        self.responses["/accounts.login"] = {
            "errorCode": 403042,
            "errorDetails": "private",
        }
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(self.respond))
        with patch(
            "roombapy_cloud.roomba.httpx2.AsyncClient", return_value=http
        ):
            client = RoombaCloudClient("me@example.org", "p+&=")
            with self.assertRaises(RoombaCloudAuthError) as caught:
                await client.connect()
            self.assertIsInstance(caught.exception, RoombaCloudError)
            self.assertNotIn("private", str(caught.exception))
            self.assertTrue(http.is_closed)
            self.assertFalse(client.connected)
            self.assertNotIn("/v2/login", self.paths)

    async def test_untrusted_discovery_cannot_redirect_password(self):
        endpoints = cast(
            "dict[str, object]", self.responses["/v1/discover/endpoints"]
        )
        config = cast("dict[str, object]", endpoints["gigya"])
        config["datacenter_domain"] = "us1.gigya.com.example.org"
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.respond)
        ) as http:
            with self.assertRaises(RoombaCloudServiceError):
                await RoombaCloudClient(
                    "me@example.org", "p+&=", http=http
                ).connect()
        self.assertEqual(self.paths, ["/v1/discover/endpoints"])

    async def test_connection_failure_preserves_cause(self):
        def fail(_request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectTimeout("timeout")

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(fail)
        ) as http:
            with self.assertRaises(RoombaCloudConnectionError) as caught:
                await RoombaCloudClient(
                    "me@example.org", "p+&=", http=http
                ).connect()
        self.assertIsInstance(
            caught.exception.__cause__, httpx2.ConnectTimeout
        )
