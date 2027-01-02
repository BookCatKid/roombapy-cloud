"""Constructed Classic scheduled team registrations and primary shadow updates."""

import json
import unittest
from calendar import Day
from concurrent.futures import Future
from dataclasses import replace
from datetime import time
from typing import TYPE_CHECKING, Never, cast, override
from unittest.mock import patch

import httpx2
from awscrt.mqtt_request_response import (
    RequestOptions,
    Response,
    StreamingOperationOptions,
)

from roombapy_cloud import (
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    ScheduledCleaning,
    ShadowRejected,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import AccountRobot, read_inventory
from roombapy_cloud.client import ShadowClient
from roombapy_cloud.shadows import ShadowSnapshot, ShadowState, parse_schedule
from roombapy_cloud.teaming import TeamAction
from tests.assertions import present

if TYPE_CHECKING:
    from roombapy_cloud.schedules import ScheduleRow
    from tests.publisher import ShadowPublication


def action(key: str, day: int) -> TeamAction:
    return {
        "team_id": key,
        "start": {"day": [day], "hour": 0, "minute": 5},
        "ignore_primary_failure": False,
        "cmd": {"command": "start"},
    }


class ScheduledTeams(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.robot: AccountRobot
        self.mop: AccountRobot
        self.cleaning: ScheduledCleaning
        self.previous: ScheduleRow
        self.state: ShadowState
        self.snapshot: ShadowSnapshot
        self.calls: list[str]
        self.reply: list[TeamAction]
        self.written: object | None
        self.shadow_update: ShadowPublication | None
        self.conflict: bool
        self.shadows: ShadowClient
        self.client: Gateway

    @override
    async def asyncSetUp(self) -> None:
        self.robot, self.mop = read_inventory(
            {
                "robots": {
                    "a": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {
                            "team": 1,
                            "multiPass": 2,
                            "sched": 3,
                            "ns": 1,
                        },
                    },
                    "b": {
                        "sku": "m610020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                }
            }
        ).robots
        self.cleaning = ScheduledCleaning(
            days=frozenset({Day.SUNDAY, Day.WEDNESDAY}),
            local_time=time(0, 5),
            enabled=True,
            repeats_weekly=True,
            preferences=CleaningPreferences(passes=CleaningPasses.SINGLE),
        )
        self.previous = {
            "start": {"day": [6], "hour": 21, "min": 5},
            "type": 0,
            "enabled": True,
            "cmdStr": "{'command':'start','params':{'team':{'team_id':'primary1'}}}",
        }
        self.state = {"reported": {"cleanSchedule2": [self.previous]}}
        self.snapshot = {"state": self.state, "version": 9, "timestamp": 1}
        self.calls = []
        self.reply = [
            action("wed00001", 3),
            action("retained", 4),
            action("sun00001", 0),
        ]
        self.written = None
        self.shadow_update = None
        self.conflict = False
        self.shadows = ShadowClient(self)
        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://gateway.example",
                transport=httpx2.MockTransport(self.gateway),
            )
        )
        self.client = Gateway(http, app_id="demo")
        self.enterContext(
            patch(
                "roombapy_cloud.teaming.choice",
                side_effect="primary1retainedsun00001sun00001wed00001",
            )
        )

    def gateway(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request.method)
        self.assertEqual(request.url.host, "gateway.example")
        if request.method == "GET":
            self.assertEqual(request.url.path, "/v1/a/team")
            rows = [action("retained", 4)]
        else:
            self.assertEqual(request.url.path, "/v1/a/team/config")
            self.written = cast("object", json.loads(request.content))
            rows = self.reply
        return httpx2.Response(
            200,
            json={
                "teaming": {
                    "primary": [
                        {
                            "secondary_robot_id": "b",
                            "teaming_type": "scheduled",
                            "scheduled_data": {"schedule": rows},
                        }
                    ]
                }
            },
        )

    def create_stream(self, _options: StreamingOperationOptions, /) -> Never:
        raise AssertionError("Schedule mutations must not subscribe")

    def make_request(self, request: RequestOptions, /) -> Future[Response]:
        request.validate()
        topic = request.publish_topic
        expected = "$aws/things/a/shadow"
        if self.robot.capabilities.supports_named_shadows:
            expected += "/name/rw-schedule"
        self.assertEqual(topic.rsplit("/", 1)[0], expected)
        self.calls.append(topic.rsplit("/", 1)[1])
        reply: Future[Response] = Future()
        if topic.endswith("/get"):
            reply.set_result(
                Response(
                    topic + "/accepted", json.dumps(self.snapshot).encode()
                )
            )
        else:
            self.shadow_update = cast(
                "ShadowPublication", json.loads(request.payload)
            )
            assert "clientToken" in self.shadow_update
            self.assertEqual(
                self.shadow_update.pop("clientToken"),
                request.correlation_token,
            )
            if self.conflict:
                reply.set_result(
                    Response(topic + "/rejected", b'{"code":409}')
                )
            else:
                reply.set_result(
                    Response(topic + "/accepted", b'{"version":10}')
                )
        return reply

    async def register(self):
        return await self.client.schedule_teaming(
            self.robot,
            self.cleaning,
            Cleaning(robot=self.mop),
            shadows=self.shadows,
            ignore_primary_failure=False,
        )

    async def test_weekdays_have_distinct_ids_and_preserve_existing_actions(
        self,
    ):
        sunday, wednesday = await self.register()
        self.assertEqual(self.calls, ["get", "GET", "POST", "update"])
        self.assertEqual(
            self.written,
            {
                "secondary_robot_id": "b",
                "teaming_type": "scheduled",
                "teaming_data": {
                    "schedule": [
                        action("retained", 4),
                        action("sun00001", 0),
                        action("wed00001", 3),
                    ]
                },
            },
        )
        update = present(self.shadow_update)
        assert "version" in update
        self.assertEqual(update["version"], 9)
        desired = update["state"]["desired"]
        assert "cleanSchedule2" in desired
        previous, first, second = desired["cleanSchedule2"]
        self.assertEqual(previous, self.previous)
        for row, day, key in ((first, 0, "sun00001"), (second, 3, "wed00001")):
            self.assertEqual(row["start"], {"day": [day], "hour": 0, "min": 5})
            self.assertEqual(row["type"], 0)
            self.assertIs(row["enabled"], True)
            assert "cmdStr" in row
            self.assertEqual(
                json.loads(row["cmdStr"].replace("'", '"')),
                {
                    "command": "start",
                    "params": {
                        "twoPass": False,
                        "noAutoPasses": True,
                        "team": {"team_id": key},
                    },
                },
            )
        schedule = parse_schedule(
            {"timestamp": 2, "state": {"reported": desired}}, robot_id="a"
        )
        entries = present(schedule.entries)
        self.assertEqual(schedule.entries_for_team(sunday), (entries[1],))
        self.assertEqual(schedule.entries_for_team(wednesday), (entries[2],))

    async def test_once_with_disabled_neighbor_and_object_commands(self):
        self.previous["enabled"] = False
        self.previous["start"]["hour"] = 23
        (self.robot,) = read_inventory(
            {
                "robots": {
                    "a": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {
                            "team": 1,
                            "multiPass": 2,
                            "sched": 1,
                            "ns": 0,
                        },
                    }
                }
            }
        ).robots
        self.cleaning = replace(
            self.cleaning, days=frozenset({Day.SUNDAY}), repeats_weekly=False
        )
        self.reply.pop(0)
        await self.register()
        desired = present(self.shadow_update)["state"]["desired"]
        assert "cleanSchedule2" in desired
        row = desired["cleanSchedule2"][1]
        self.assertEqual(row["type"], 1)
        assert "cmd" in row and "params" in row["cmd"]
        assert "team" in row["cmd"]["params"]
        self.assertEqual(row["cmd"]["params"]["team"]["team_id"], "sun00001")

    async def test_week_boundary_conflict_stops_before_gateway(self):
        self.previous["start"]["min"] = 6
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            await self.register()
        self.assertEqual(self.calls, ["get"])

    async def test_capacity_counts_each_weekday_before_writes(self):
        self.state["reported"]["cleanSchedule2"] = [self.previous] * 13
        with self.assertRaisesRegex(ValueError, "14"):
            await self.register()
        self.assertIsNone(self.written)
        self.assertIsNone(self.shadow_update)

    async def test_missing_confirmation_leaves_primary_alone(self):
        self.reply.pop(0)
        with self.assertRaisesRegex(ValueError, "confirm"):
            await self.register()
        self.assertEqual(self.calls, ["get", "GET", "POST"])

    async def test_missing_retained_action_blocks_primary_write(self):
        self.reply.pop(1)
        with self.assertRaisesRegex(ValueError, "confirm"):
            await self.register()
        self.assertIsNone(self.shadow_update)

    async def test_conflict_after_registration_does_not_retry_either_write(
        self,
    ):
        self.conflict = True
        with self.assertRaises(ShadowRejected) as caught:
            await self.register()
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(self.calls, ["get", "GET", "POST", "update"])
