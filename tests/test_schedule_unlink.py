"""Constructed schedule shadows for the Android favorite and teaming workflows."""

import json
import unittest
from calendar import Day
from concurrent.futures import Future
from dataclasses import replace
from datetime import time
from typing import Never, NotRequired, TypedDict, cast, override

import httpx2
from awscrt.mqtt_request_response import (
    RequestOptions,
    Response,
    StreamingOperationOptions,
)

from roombapy_cloud import Favorite, ScheduledCleaning, ShadowRejected
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import AccountRobot, read_inventory
from roombapy_cloud.client import ShadowClient
from roombapy_cloud.commands import CommandPayload
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.schedules import ScheduleStart
from roombapy_cloud.teaming import (
    TeamAction,
    TeamConfigurationRecord,
    TeamingConfiguration,
    parse_teaming_configurations,
)
from tests.assertions import present


class FixtureCommand(CommandPayload, total=False):
    custom: dict[str, bool]
    extension: dict[str, list[int | bool]]


class FixtureRow(TypedDict):
    type: int
    enabled: bool
    start: ScheduleStart
    cmd: NotRequired[FixtureCommand]
    cmdStr: NotRequired[str]
    extra: NotRequired[dict[str, int]]


class DailySchedule(TypedDict):
    cycle: list[str]
    h: list[int]
    m: list[int]


class ScheduleFields(TypedDict, total=False):
    cleanSchedule: DailySchedule
    cleanSchedule2: list[FixtureRow]
    batPct: int


class SnapshotState(TypedDict):
    reported: ScheduleFields
    desired: NotRequired[dict[str, object]]


class ScheduleSnapshot(TypedDict):
    timestamp: int
    version: NotRequired[int]
    state: SnapshotState


class UpdateState(TypedDict):
    desired: ScheduleFields


class RequestPayload(TypedDict, total=False):
    clientToken: str
    version: int
    state: UpdateState


class ScheduleUnlink(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.client: ShadowClient
        self.rejection: int | None
        self.favorite: Favorite
        self.snapshot: ScheduleSnapshot
        self.row: FixtureRow
        self.requests: list[tuple[str, RequestPayload]]

    @override
    def setUp(self) -> None:
        self.client = ShadowClient(self, iot_topic_prefix="region/iot")
        self.requests = []
        self.rejection = None
        (self.favorite,) = parse_favorites([{"favorite_id": "morning"}])
        self.row = {
            "type": 0,
            "enabled": True,
            "start": {"day": [1, 6], "hour": 7, "min": 15},
            "cmd": {"command": "start", "favorite_id": "morning"},
        }
        self.snapshot = {
            "timestamp": 123,
            "version": 17,
            "state": {"reported": {"cleanSchedule2": [self.row]}},
        }

    def create_stream(self, _options: StreamingOperationOptions, /) -> Never:
        raise AssertionError(
            "Schedule mutations should not subscribe to streams"
        )

    def make_request(self, request: RequestOptions, /) -> Future[Response]:
        request.validate()
        topic = request.publish_topic
        payload = cast("RequestPayload", json.loads(request.payload))
        assert "clientToken" in payload
        self.assertEqual(payload.pop("clientToken"), request.correlation_token)
        self.requests.append((topic, payload))
        response: Future[Response] = Future()
        result: ScheduleSnapshot | dict[str, object]
        if topic.endswith("/get"):
            result = self.snapshot
        elif self.rejection:
            response.set_result(
                Response(
                    topic + "/rejected",
                    json.dumps({"code": self.rejection}).encode(),
                )
            )
            return response
        else:
            assert "state" in payload
            result = {
                "version": 18,
                "timestamp": 124,
                "state": payload["state"],
            }
        response.set_result(
            Response(topic + "/accepted", json.dumps(result).encode())
        )
        return response

    def robot(self, sched: int = 1, ns: int = 0) -> AccountRobot:
        (robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"sched": sched, "ns": ns},
                    }
                }
            }
        ).robots
        return robot

    async def test_unnamed_schedule_keeps_unrelated_entries_and_command_fields(
        self,
    ):
        base = "region/iot/things/unit/shadow"
        other: FixtureRow = {
            **self.row,
            "cmd": {"command": "start", "favorite_id": "other"},
        }
        command: FixtureCommand = {
            "command": "start",
            "params": {"twoPass": False},
            "regions": [{"region_id": "5", "type": "rid"}],
            "extension": {"opaque": [0, False]},
        }
        linked: FixtureRow = {
            **self.row,
            "enabled": False,
            "cmd": {**command, "favorite_id": "morning"},
        }
        state = self.snapshot["state"]
        state["reported"].update(
            cleanSchedule2=[self.row, other, linked], batPct=75
        )
        state["desired"] = {"childLock": True}
        robot = self.robot()
        schedule = await self.client.schedule(robot)
        self.assertEqual(
            len(present(schedule.entries_for_favorite(self.favorite))), 2
        )
        self.assertEqual(
            await self.client.unlink_schedule_favorite(robot, self.favorite), 2
        )
        expected = [
            {**self.row, "cmd": {"command": "start"}},
            other,
            {**linked, "cmd": command},
        ]
        self.assertEqual(
            self.requests,
            [
                (base + "/get", {}),
                (base + "/get", {}),
                (
                    base + "/update",
                    {
                        "version": 17,
                        "state": {"desired": {"cleanSchedule2": expected}},
                    },
                ),
            ],
        )

    async def test_named_string_commands_keep_encoding_and_no_invented_start(
        self,
    ):
        self.row.pop("cmd")
        self.row["cmdStr"] = (
            r"{'favorite_id':'morning','pmap_id':'Ann\u0027s'}"
        )
        other: FixtureRow = {**self.row, "cmdStr": "{'command':'clean'}"}
        reported = self.snapshot["state"]["reported"]
        assert "cleanSchedule2" in reported
        reported["cleanSchedule2"].append(other)
        self.assertEqual(
            await self.client.unlink_schedule_favorite(
                self.robot(3, 1), self.favorite
            ),
            1,
        )
        (read, _), (write, payload) = self.requests
        base = "region/iot/things/unit/shadow/name/rw-schedule"
        self.assertEqual((read, write), (base + "/get", base + "/update"))
        assert "state" in payload
        assert "cleanSchedule2" in payload["state"]["desired"]
        self.assertEqual(
            payload["state"]["desired"]["cleanSchedule2"],
            [{**self.row, "cmdStr": r"{'pmap_id': 'Ann\u0027s'}"}, other],
        )

    async def test_team_unlink_retains_cleanings_and_unrelated_settings(self):
        (action,) = parse_teaming_configurations(
            {
                "teaming": {
                    "primary": [scheduled_pair("mop", [follow_up("one")])]
                }
            },
            robot_id="unit",
        )
        other: FixtureRow = {
            **self.row,
            "cmd": {
                "command": "start",
                "params": {"team": {"team_id": "other"}},
            },
        }
        linked: FixtureRow = {
            **self.row,
            "cmd": {
                "command": "start",
                "params": {"team": {"team_id": "one"}},
            },
        }
        with_passes: FixtureRow = {
            **self.row,
            "cmd": {
                "command": "start",
                "favorite_id": "morning",
                "params": {"team": {"team_id": "one"}, "twoPass": False},
            },
        }
        self.snapshot["state"]["reported"]["cleanSchedule2"] = [
            other,
            linked,
            with_passes,
        ]
        self.assertEqual(
            await self.client.unlink_schedule_team(self.robot(), action), 2
        )
        (_, _), (topic, payload) = self.requests
        self.assertTrue(topic.endswith("/shadow/update"))
        assert "version" in payload
        self.assertEqual(payload["version"], 17)
        assert "state" in payload
        assert "cleanSchedule2" in payload["state"]["desired"]
        self.assertEqual(
            payload["state"]["desired"]["cleanSchedule2"],
            [
                other,
                {**self.row, "cmd": {"command": "start"}},
                {
                    **self.row,
                    "cmd": {
                        "command": "start",
                        "favorite_id": "morning",
                        "params": {"twoPass": False},
                    },
                },
            ],
        )

    async def test_scheduled_removal_rebuilds_only_the_affected_pair(self):
        first, keep = follow_up("one"), follow_up("two")
        assert "start" in keep
        keep["start"]["day"] = []
        keep["cmd"]["regions"] = [{"region_id": "3", "type": "rid"}]
        current = [first, keep]
        gateway = {
            "teaming": {
                "primary": [
                    scheduled_pair("mop", current),
                    scheduled_pair("other", [follow_up("other")]),
                ]
            }
        }
        writes: list[tuple[str, object]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.method == "GET":
                self.assertEqual(request.url.path, "/v1/unit/team")
                return httpx2.Response(200, json=gateway)
            self.assertEqual(request.method, "POST")
            writes.append(
                (request.url.path, cast("object", json.loads(request.content)))
            )
            return httpx2.Response(200, json={"teaming": {}})

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://gateway.example",
                transport=httpx2.MockTransport(respond),
            )
        )
        cloud = Gateway(http, app_id="demo")
        primary = self.robot()
        (mop,) = read_inventory(
            {"robots": {"mop": {"sku": "m610020", "password": "dummy"}}}
        ).robots
        action, final, other = await cloud.teaming_configurations(primary)

        async def remove(item: TeamingConfiguration) -> bool:
            return await cloud.remove_scheduled_teaming(
                primary, mop, item, shadows=self.client
            )

        state = self.snapshot["state"]
        assert "cmd" in self.row
        self.row["cmd"]["params"] = {"team": {"team_id": "one"}}
        with self.assertRaisesRegex(ValueError, "still linked"):
            await remove(action)
        with self.assertRaisesRegex(ValueError, "different robot pair"):
            await remove(other)
        state["desired"] = {"cleanSchedule2": []}
        with self.assertRaisesRegex(ValueError, "pending"):
            await remove(action)
        del state["desired"]
        assert "params" in self.row["cmd"]
        assert "team" in self.row["cmd"]["params"]
        self.row["cmd"]["params"]["team"]["team_id"] = "two"
        assert "start" in first
        first["start"]["minute"] = 28
        with self.assertRaisesRegex(ValueError, "changed"):
            await remove(action)
        first["start"]["minute"] = 15
        current.append(first)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            await remove(action)
        current.pop()
        keep["cancelled"] = True
        with self.assertRaisesRegex(ValueError, "preserve"):
            await remove(action)
        del keep["cancelled"]
        del keep["ignore_primary_failure"]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            await remove(action)
        keep["ignore_primary_failure"] = False
        self.assertEqual(writes, [])
        self.assertTrue(await remove(action))
        current.remove(first)
        self.assertFalse(await remove(action))
        state["reported"]["cleanSchedule2"] = []
        self.assertTrue(await remove(final))
        self.assertEqual(
            writes,
            [
                (
                    "/v1/unit/team/config",
                    {
                        "secondary_robot_id": "mop",
                        "teaming_type": "scheduled",
                        "teaming_data": {"schedule": [keep]},
                    },
                ),
                (
                    "/v1/unit/team/delete",
                    {"secondary_robot_id": "mop", "teaming_type": "scheduled"},
                ),
            ],
        )
        self.assertTrue(
            all(topic.endswith("/get") for topic, _ in self.requests)
        )

    async def test_add_daily_preserves_other_cycles_and_disabled_times(self):
        daily: DailySchedule = {
            "cycle": [
                "clean",
                "none",
                "none",
                "quick",
                "none",
                "none",
                "none",
            ],
            "h": [7, 12, 14, 9, 10, 7, 13],
            "m": [1, 2, 3, 4, 5, 6, 7],
        }
        self.snapshot["state"]["reported"] = {"cleanSchedule": daily}
        await self.client.add_scheduled_cleaning(
            self.robot(0),
            ScheduledCleaning.weekly({Day.MONDAY, Day.FRIDAY}, time(8, 15)),
        )
        topic, payload = self.requests[-1]
        self.assertEqual(topic, "region/iot/things/unit/shadow/update")
        self.assertEqual(
            payload,
            {
                "version": 17,
                "state": {
                    "desired": {
                        "cleanSchedule": {
                            "cycle": [
                                "clean",
                                "start",
                                "none",
                                "quick",
                                "none",
                                "start",
                                "none",
                            ],
                            "h": [7, 8, 14, 9, 10, 8, 13],
                            "m": [1, 15, 3, 4, 5, 15, 7],
                        }
                    }
                },
            },
        )
        self.requests.clear()
        with self.assertRaises(ValueError):
            await self.client.add_scheduled_cleaning(
                self.robot(0), ScheduledCleaning.weekly({Day.SUNDAY}, time(19))
            )
        self.assertTrue(all(t.endswith("/get") for t, _ in self.requests))

    async def test_add_preserves_opaque_entries_and_never_retries_conflict(
        self,
    ):
        assert "cmd" in self.row
        self.row["cmd"]["custom"] = {"keep": False}
        self.rejection = 409
        with self.assertRaises(ShadowRejected):
            await self.client.add_scheduled_cleaning(
                self.robot(sched=2, ns=1),
                ScheduledCleaning.weekly({Day.SATURDAY}, time(10, 15)),
            )
        self.assertEqual(len(self.requests), 2)
        topic, payload = self.requests[-1]
        self.assertEqual(
            topic, "region/iot/things/unit/shadow/name/rw-schedule/update"
        )
        assert "version" in payload
        self.assertEqual(payload["version"], 17)
        assert "state" in payload
        assert "cleanSchedule2" in payload["state"]["desired"]
        old, new = payload["state"]["desired"]["cleanSchedule2"]
        self.assertEqual(old, self.row)
        assert "cmdStr" in new
        self.assertEqual(new["cmdStr"], "{'command': 'start'}")

    async def test_add_rejects_pending_changes_conflicts_and_full_schedules(
        self,
    ):
        entry = ScheduledCleaning.weekly({Day.MONDAY}, time(10, 14))
        with self.assertRaisesRegex(ValueError, "conflict"):
            await self.client.add_scheduled_cleaning(self.robot(), entry)
        self.snapshot["state"]["desired"] = {"cleanSchedule2": []}
        with self.assertRaisesRegex(ValueError, "pending"):
            await self.client.add_scheduled_cleaning(self.robot(), entry)
        del self.snapshot["state"]["desired"]
        self.snapshot["state"]["reported"]["cleanSchedule2"] = [self.row] * 14
        with self.assertRaisesRegex(ValueError, "14"):
            await self.client.add_scheduled_cleaning(
                self.robot(), ScheduledCleaning.weekly({Day.FRIDAY}, time(10))
            )
        self.assertTrue(all(t.endswith("/get") for t, _ in self.requests))

    async def test_toggle_matches_fresh_entry_even_after_reordering(self):
        robot = self.robot(2, ns=1)
        cmd = "{'command':'start','favorite_id':'morning','custom':0}"
        self.row.pop("cmd")
        self.row.update(cmdStr=cmd, extra={"x": 0})
        (entry,) = present((await self.client.schedule(robot)).entries)
        other: FixtureRow = {
            **self.row,
            "start": {"day": [2], "hour": 8, "min": 0},
        }
        self.snapshot["state"]["reported"]["cleanSchedule2"] = [
            other,
            self.row,
        ]
        await self.client.set_scheduled_cleaning_enabled(
            robot, entry, enabled=False
        )
        self.assertEqual(
            self.requests[-1][1],
            {
                "version": 17,
                "state": {
                    "desired": {
                        "cleanSchedule2": [
                            other,
                            {**self.row, "enabled": False},
                        ]
                    }
                },
            },
        )

    async def test_toggle_refuses_ambiguous_stale_foreign_or_conflicting_items(
        self,
    ):
        robot = self.robot()
        self.row["enabled"] = False
        (entry,) = present((await self.client.schedule(robot)).entries)
        reported = self.snapshot["state"]["reported"]
        assert "cleanSchedule2" in reported
        rows = reported["cleanSchedule2"]
        await self.client.set_scheduled_cleaning_enabled(
            robot, entry, enabled=False
        )
        rows.append(self.row)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            await self.client.set_scheduled_cleaning_enabled(
                robot, entry, enabled=True
            )
        rows[1] = {
            **self.row,
            "enabled": True,
            "start": {"day": [1], "hour": 9, "min": 30},
        }
        with self.assertRaisesRegex(ValueError, "conflict"):
            await self.client.set_scheduled_cleaning_enabled(
                robot, entry, enabled=True
            )
        rows.pop(0)
        with self.assertRaisesRegex(ValueError, "changed"):
            await self.client.set_scheduled_cleaning_enabled(
                robot, entry, enabled=True
            )
        with self.assertRaisesRegex(ValueError, "another robot"):
            await self.client.set_scheduled_cleaning_enabled(
                replace(robot, robot_id="other"), entry, enabled=True
            )
        self.assertTrue(all(t.endswith("/get") for t, _ in self.requests))

    async def test_toggle_daily_uses_start_and_none_without_changing_time(
        self,
    ):
        daily: DailySchedule = {
            "cycle": ["none", "quick"] + ["none"] * 5,
            "h": [7] * 7,
            "m": [25] * 7,
        }
        self.snapshot["state"]["reported"] = {"cleanSchedule": daily}
        robot = self.robot(0)
        sunday, monday, *_ = present(
            (await self.client.schedule(robot)).entries
        )
        for entry, enabled, expected in (
            (sunday, True, ["start", "quick"]),
            (monday, False, ["none", "none"]),
        ):
            await self.client.set_scheduled_cleaning_enabled(
                robot, entry, enabled=enabled
            )
            payload = self.requests[-1][1]
            assert "state" in payload
            assert "cleanSchedule" in payload["state"]["desired"]
            result = payload["state"]["desired"]["cleanSchedule"]
            self.assertEqual(
                result, {**daily, "cycle": expected + ["none"] * 5}
            )

    async def test_version_conflict_is_not_retried(self):
        self.rejection = 409
        with self.assertRaises(ShadowRejected) as caught:
            await self.client.unlink_schedule_favorite(
                self.robot(), self.favorite
            )
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(len(self.requests), 2)

    async def test_no_links_and_unsafe_snapshots_never_publish_updates(self):
        with self.assertRaises(ValueError):
            await self.client.unlink_schedule_favorite(
                self.robot(0), self.favorite
            )
        self.assertEqual(self.requests, [])
        state = self.snapshot["state"]
        state["reported"]["cleanSchedule2"] = []
        self.assertEqual(
            await self.client.unlink_schedule_favorite(
                self.robot(), self.favorite
            ),
            0,
        )
        state["reported"]["cleanSchedule2"] = [self.row]
        state["desired"] = {"cleanSchedule2": []}
        with self.assertRaisesRegex(ValueError, "pending"):
            await self.client.unlink_schedule_favorite(
                self.robot(), self.favorite
            )
        del state["desired"]
        del self.snapshot["version"]
        with self.assertRaisesRegex(ValueError, "version"):
            await self.client.unlink_schedule_favorite(
                self.robot(), self.favorite
            )
        self.assertTrue(
            all(topic.endswith("/get") for topic, _ in self.requests)
        )


def follow_up(team_id: str) -> TeamAction:
    return {
        "team_id": team_id,
        "ignore_primary_failure": False,
        "cmd": {"command": "start"},
        "start": {"day": [1], "hour": 7, "minute": 15},
    }


def scheduled_pair(
    robot_id: str, actions: list[TeamAction]
) -> TeamConfigurationRecord:
    return {
        "secondary_robot_id": robot_id,
        "teaming_type": "scheduled",
        "scheduled_data": {"schedule": actions},
    }
