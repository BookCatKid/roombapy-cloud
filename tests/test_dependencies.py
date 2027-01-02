"""Classic account links using sanitized map and schedule identifiers."""

import json
import unittest
from pathlib import Path

import httpx2

from roombapy_cloud import RoombaCloudClient
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.shadows import parse_schedule
from tests.assertions import present


class Dependencies(unittest.IsolatedAsyncioTestCase):
    async def test_preview_shares_snapshots_and_keeps_area_scopes(
        self,
    ) -> None:
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        room = {
            "command": "start",
            "robot_id": "downstairs",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"region_id": "3", "type": "rid"}],
        }
        responses: dict[str, object] = {
            **json.loads(path.read_text()),
            "/v1/user/favorites": [
                {"favorite_id": "breakfast", "commanddefs": [room]},
                {
                    "favorite_id": "old",
                    "commanddefs": [{**room, "pmapv_id": "old"}],
                },
                {
                    "favorite_id": "other",
                    "commanddefs": [{**room, "robot_id": "upstairs"}],
                },
            ],
        }
        responses["/v1/user/households"] = [
            {
                "household_id": "home",
                "household_name": "Demo",
                "household_robots": [{"robot_id": "downstairs"}],
            }
        ]
        responses["/v1/households/home/settings/schedule"] = {
            "household_schedules": [
                {
                    "household_schedule_id": "group",
                    "schedules": [
                        {
                            "schedule_id": "one",
                            "options": {
                                "robot_id": "downstairs",
                                "enabled": False,
                                "frequency": "ONCE",
                                "start": {"day": [0], "hour": 0, "min": 0},
                                "commands": [{"favorite_id": "breakfast"}],
                            },
                        }
                    ],
                }
            ]
        }
        responses["/v1/downstairs/team"] = {
            "teaming": {
                "primary": [
                    {
                        "secondary_robot_id": "mop",
                        "teaming_type": "scheduled",
                        "scheduled_data": {
                            "schedule": [
                                {
                                    "team_id": "pair",
                                    "cmd": {
                                        "command": "start",
                                        "pmap_id": "floor",
                                        "regions": [
                                            {"type": "rid", "region_id": "3"}
                                        ],
                                    },
                                    "start": {
                                        "day": [3],
                                        "hour": 9,
                                        "minute": 0,
                                    },
                                }
                            ]
                        },
                    },
                    {
                        "secondary_robot_id": "mop",
                        "teaming_type": "everytime",
                        "teaming_enable": "false",
                        "everytime_data": {
                            "cmd": {"command": "start"},
                            "teaming_time": "post_mission",
                            "triggers": [
                                {"type": "zid", "zid": "3", "pmap_id": "floor"}
                            ],
                        },
                    },
                ]
            }
        }
        primary = parse_schedule(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "enabled": False,
                                "type": 0,
                                "start": {"day": [3], "hour": 9, "min": 0},
                                "cmd": {
                                    "command": "start",
                                    "params": {"team": {"team_id": "pair"}},
                                },
                            },
                            {
                                "enabled": True,
                                "type": 0,
                                "start": {"day": [0], "hour": 10, "min": 0},
                                "cmd": {
                                    "command": "start",
                                    "favorite_id": "breakfast",
                                },
                            },
                        ]
                    }
                },
            },
            robot_id="downstairs",
        )
        reads: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path not in ("/accounts.login", "/v2/login"):
                self.assertEqual(request.method, "GET")
                reads.append(request.url.path)
            return httpx2.Response(200, json=responses[request.url.path])

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient(
                "demo@example.org", "dummy", http=http
            ) as client,
        ):
            robot, legacy = await client.robots()
            (floor,) = await client.smart_maps(robot)
            favorites = await client.favorites()
            links = await client.cleaning_dependencies(
                favorites=favorites, schedules=[primary]
            )
        self.assertCountEqual(
            reads,
            [
                "/v1/discover/endpoints",
                "/v1/downstairs/pmaps",
                "/v1/user/favorites",
                "/v1/downstairs/team",
                "/v1/user/households",
                "/v1/households/home/settings/schedule",
            ],
        )
        self.assertEqual(links.unchecked_teams, (legacy,))
        team, trigger = links.teams
        first, second = present(primary.entries)
        breakfast, older, _ = favorites
        self.assertEqual(links.affected_by(team).entries, (first,))
        (mop_floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "other",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Hall"}]
                    },
                }
            ],
            robot_id="mop",
        )
        hall = links.affected_by(mop_floor.room("Hall"))
        self.assertEqual(hall.teams, (team,))
        self.assertEqual(hall.entries, (first,))
        self.assertEqual(links.affected_by(breakfast).entries, (second,))
        self.assertEqual(
            links.affected_by(floor).favorites, (breakfast, older)
        )
        kitchen = links.affected_by(floor.room("Kitchen"))
        self.assertEqual(kitchen.favorites, (breakfast,))
        self.assertEqual(kitchen.entries, (second,))
        self.assertEqual(kitchen.teams, ())
        (assignment,) = kitchen.smart_clean
        self.assertIs(assignment.favorite, breakfast)
        table = links.affected_by(floor.zone("Table"))
        self.assertEqual(table.favorites, ())
        self.assertEqual(table.entries, ())
        self.assertEqual(table.teams, (trigger,))
