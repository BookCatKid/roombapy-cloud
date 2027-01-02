"""Constructed AWS IoT shadow documents and subscription events."""

from __future__ import annotations

import asyncio
import json
import unittest
import weakref
from concurrent.futures import Future
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, override

import httpx2
from awscrt.mqtt_request_response import (
    IncomingPublishEvent,
    Response,
    SubscriptionStatusEvent,
)
from awscrt.mqtt_request_response import (
    SubscriptionStatusEventType as Status,
)

from roombapy_cloud import (
    CommandEventType,
    CommandName,
    MapVersion,
    NotificationAction,
    PadWetness,
    RoombaCloudAuthError,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.client import ShadowClient
from roombapy_cloud.controls import ControlClient
from roombapy_cloud.discovery import parse_app_services
from roombapy_cloud.docks import DockCapability, DockMode, DockState
from roombapy_cloud.faults import FaultKind, FaultReason
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.missions import (
    TimelineReport,
    TravelDestination,
    parse_mission_timeline,
)
from roombapy_cloud.notifications import NotificationBatch, NotificationState
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.session import AccountSession, LoginResponse
from roombapy_cloud.shadows import (
    BatteryType,
    FirmwareUpdateStatus,
    StateSource,
)
from roombapy_cloud.teaming import TeamingDetail
from tests.assertions import present
from tests.fixtures import MISSION_STATUS

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Iterable, Mapping

    from awscrt.mqtt_request_response import (
        RequestOptions,
        StreamingOperationOptions,
    )

    from roombapy_cloud.account import AccountRobot, CapabilityFields
    from roombapy_cloud.maps import SmartMap
    from roombapy_cloud.shadows import CurrentState

TOPIC = "$aws/things/vacuum/shadow/name/ro-currentstate"


class Stream:
    def __init__(
        self, transport: Broker, options: StreamingOperationOptions
    ) -> None:
        self.transport: Broker = transport
        self.options: StreamingOperationOptions = options

    def open(self) -> None:
        self.transport.opened.set_result(self.options)


class Broker:
    def __init__(self) -> None:
        self.opened: asyncio.Future[StreamingOperationOptions] = (
            asyncio.get_running_loop().create_future()
        )
        self.requests: asyncio.Queue[Future[Response]] = asyncio.Queue()
        self.stream_ref: weakref.ReferenceType[Stream]

    def create_stream(self, options: StreamingOperationOptions) -> Stream:
        options.validate()
        stream = Stream(self, options)
        self.stream_ref = weakref.ref(stream)
        return stream

    def make_request(self, options: RequestOptions) -> Future[Response]:
        options.validate()
        reply: Future[Response] = Future()
        self.requests.put_nowait(reply)
        return reply

    def status(self, status: Status, error: Exception | None = None) -> None:
        present(self.opened.result().subscription_status_listener)(
            SubscriptionStatusEvent(status, error)
        )

    def update(
        self,
        version: int,
        reported: Mapping[str, object],
        *,
        desired: bool = False,
        timestamp: int = 100,
        metadata: Mapping[str, object] | None = None,
    ) -> None:
        document: dict[str, object] = {
            "timestamp": timestamp,
            "version": version,
            "state": {"desired" if desired else "reported": reported},
        }
        if metadata is not None:
            document["metadata"] = {"reported": metadata}
        present(self.opened.result().incoming_publish_listener)(
            IncomingPublishEvent(
                self.opened.result().subscription_topic_filter,
                json.dumps(document).encode(),
            )
        )

    async def snapshot(
        self,
        version: int | None,
        *,
        topic: str = TOPIC,
        reported: Mapping[str, object] | None = None,
        metadata: Mapping[str, object] | None = None,
        timestamp: int = 100,
    ) -> None:
        reply = await self.requests.get()
        payload: dict[str, object] = {
            "timestamp": timestamp,
            "state": {
                "reported": {"batPct": 80} if reported is None else reported
            },
            "version": version,
        }
        if metadata is not None:
            payload["metadata"] = {"reported": metadata}
        reply.set_result(
            Response(topic + "/get/accepted", json.dumps(payload).encode())
        )


class WatchNotifications(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.logins: int
        self.refreshes: asyncio.Queue[
            asyncio.Future[list[dict[str, object]] | None]
        ]
        self.http: httpx2.AsyncClient
        self.session: AccountSession
        self.cloud: Gateway
        self.robot: AccountRobot
        self.broker: Broker
        self.watcher: AsyncGenerator[NotificationBatch, None]
        self.first: asyncio.Task[NotificationBatch]
        self.options: StreamingOperationOptions
        self.event: dict[str, object]

    @override
    async def asyncSetUp(self) -> None:
        self.logins = 0

        async def login() -> LoginResponse:
            self.logins += 1
            return {
                "credentials": {
                    "AccessKeyId": f"synthetic-{self.logins}",
                    "SecretKey": "test-only",
                    "SessionToken": "temporary",
                    "CognitoId": "region:account",
                    "Expiration": "2099-01-01T00:00:00+0000",
                },
                "robots": {
                    "vacuum": {
                        "sku": "i710020",
                        "password": "dummy",
                        "svcDeplId": "robot",
                    }
                },
            }

        services = parse_app_services(
            {
                "current_deployment": "app",
                "deployments": {
                    "app": {
                        "irbtTopics": "account-prefix",
                        "iotTopics": "cloud",
                    },
                    "robot": {
                        "irbtTopics": "device-prefix",
                        "httpBaseAuth": "https://robot.example/",
                    },
                },
            }
        )
        self.refreshes = asyncio.Queue()

        async def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.path, "/v1/robots/vacuum/timeline")
            reply: asyncio.Future[list[dict[str, object]] | None] = (
                asyncio.get_running_loop().create_future()
            )
            self.refreshes.put_nowait(reply)
            self.assertIn(
                f"synthetic-{self.logins}/", request.headers["authorization"]
            )
            rows = await reply
            if rows is None:
                return httpx2.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            return httpx2.Response(200, json={"events": rows})

        self.http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        self.session = await self.enterAsyncContext(AccountSession(login))
        cloud = Gateway(
            self.http, app_id="app", session=self.session, services=services
        )
        (robot,) = await cloud.robots()
        self.cloud = cloud
        self.robot = robot
        self.broker = Broker()
        self.watcher = await self.enterAsyncContext(
            aclosing(cloud.watch_notifications(robot, reports=self.broker))
        )
        self.first = asyncio.create_task(anext(self.watcher))
        self.options = await self.broker.opened
        self.assertEqual(
            self.options.subscription_topic_filter,
            "account-prefix/users/region:account/event",
        )
        self.event = {
            "event_type": "HKC",
            "robot_id": "vacuum",
            "event_id": "notice",
            "event_state": 0,
            "start_time": 12,
            "event_details": {
                "details_type": "Notification",
                "details_content_id": 1,
                "details_content_version": 2,
                "details_content": {
                    "headline_text": "Tips",
                    "action_type": "content",
                },
            },
        }

    def publish(
        self, body: object, event_type: str = "MessageCenterEvent"
    ) -> None:
        present(self.options.incoming_publish_listener)(
            IncomingPublishEvent(
                self.options.subscription_topic_filter,
                json.dumps(
                    {"event_type": event_type, "event_object": body}
                ).encode(),
            )
        )

    async def test_robot_scoping_and_updates_during_snapshot(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        reply = await self.refreshes.get()
        self.publish({}, "OtherAccountEvent")
        self.publish({"robot_id": "mop"})
        self.publish(
            {
                "events": [
                    {**self.event, "robot_id": "mop"},
                    {**self.event, "event_state": 2},
                    {**self.event, "event_id": "next"},
                ]
            }
        )
        reply.set_result([self.event])
        initial = await self.first
        self.assertIs(initial.is_snapshot, True)
        self.assertIs(initial.items[0].state, NotificationState.UNREAD)
        self.assertIs(initial.items[0].action_type, NotificationAction.CONTENT)
        update = await anext(self.watcher)
        self.assertFalse(update.is_snapshot)
        self.assertEqual(
            [item.event_id for item in update.items], ["notice", "next"]
        )
        self.assertIs(update.items[0].state, NotificationState.READ)
        self.assertIs(update.items[0].action_type, NotificationAction.CONTENT)
        self.publish({**self.event, "event_state": 1})
        self.assertIs(
            (await anext(self.watcher)).items[0].state,
            NotificationState.DISMISSED,
        )
        self.assertTrue(self.refreshes.empty())

    async def test_reconnect_refreshes_the_gateway_window(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        (await self.refreshes.get()).set_result([])
        self.assertEqual((await self.first).items, ())
        self.broker.status(Status.SUBSCRIPTION_LOST)
        self.publish(self.event)
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        next_batch = asyncio.create_task(anext(self.watcher))
        (await self.refreshes.get()).set_result(
            [{**self.event, "event_id": "recovered"}]
        )
        recovered = await next_batch
        self.assertTrue(recovered.is_snapshot)
        self.assertEqual(recovered.items[0].event_id, "recovered")

    async def test_gateway_refresh_after_renewal_uses_the_new_login(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        (await self.refreshes.get()).set_result([])
        await self.first
        self.broker.status(Status.SUBSCRIPTION_LOST)
        failed = asyncio.create_task(self.cloud.notifications(self.robot))
        (await self.refreshes.get()).set_result(None)
        with self.assertRaises(RoombaCloudAuthError):
            await failed
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        resumed = asyncio.create_task(anext(self.watcher))
        (await self.refreshes.get()).set_result([self.event])
        self.assertTrue((await resumed).is_snapshot)
        self.assertEqual(self.logins, 2)

    async def test_wrong_account_topic_terminates_the_watch(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        (await self.refreshes.get()).set_result([])
        await self.first
        present(self.options.incoming_publish_listener)(
            IncomingPublishEvent("unrelated", b"{}")
        )
        with self.assertRaisesRegex(ValueError, "topic"):
            await anext(self.watcher)
        self.assertIsNone(self.broker.stream_ref())

    async def test_initial_halt_preserves_transport_error_without_http(self):
        cause = PermissionError()
        self.broker.status(Status.SUBSCRIPTION_HALTED, cause)
        with self.assertRaises(ConnectionError) as failed:
            await self.first
        self.assertIs(failed.exception.__cause__, cause)
        self.assertTrue(self.refreshes.empty())

    async def test_shutdown_interrupts_refresh_without_closing_caller_http(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        reply = await self.refreshes.get()
        await self.session.aclose()
        with self.assertRaises(StopAsyncIteration):
            await self.first
        self.assertTrue(reply.cancelled())
        self.assertFalse(self.http.is_closed)
        self.publish(self.event)

    async def test_session_releases_subscription_while_consumer_is_paused(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        (await self.refreshes.get()).set_result([])
        await self.first
        self.assertIsNotNone(self.broker.stream_ref())
        await self.session.aclose()
        self.assertIsNone(self.broker.stream_ref())
        self.publish(self.event)
        with self.assertRaises(StopAsyncIteration):
            await anext(self.watcher)

    async def test_shutdown_ends_wait_for_first_subscription(self):
        await self.session.aclose()
        with self.assertRaises(StopAsyncIteration):
            await self.first

    async def test_caller_cancellation_propagates_during_refresh(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        reply = await self.refreshes.get()
        self.first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.first
        self.assertTrue(reply.cancelled())
        self.assertEqual(len(await self.session.robots()), 1)


class WatchCurrentState(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.broker: Broker
        self.watcher: AsyncGenerator[CurrentState, None]
        self.first: asyncio.Task[CurrentState]

    @override
    async def asyncSetUp(self) -> None:
        (robot,) = read_inventory(
            {
                "robots": {
                    "vacuum": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"ns": 1},
                    }
                }
            }
        ).robots
        self.broker = Broker()
        self.watcher = await self.enterAsyncContext(
            aclosing(ShadowClient(self.broker).watch_current_state(robot))
        )
        self.first = asyncio.create_task(anext(self.watcher))
        options = await self.broker.opened
        self.assertEqual(
            options.subscription_topic_filter, TOPIC + "/update/accepted"
        )

    async def test_updates_during_initial_read_ignore_stale_and_duplicate_versions(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        self.broker.update(2, {"batPct": 22})
        self.broker.update(3, {"batPct": 33})
        self.broker.update(4, {"bin": {"full": False}})
        await self.broker.snapshot(3)
        self.assertEqual((await self.first).battery_percent, 80)
        state = await anext(self.watcher)
        self.assertEqual(state.version, 4)
        self.assertEqual(state.timestamp, datetime.fromtimestamp(100, UTC))
        self.assertEqual(state.battery_percent, 80)
        self.assertIs(state.bin_full, False)

    async def test_team_progress_uses_event_time_across_shadow_patches(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "teaming": {
                    "state": "InProgress:PrimaryRunning",
                    "teamId": "pair",
                    "ts": 100,
                }
            },
        )
        self.assertTrue((await self.first).teaming_in_progress)
        self.broker.update(2, {"batPct": 50}, timestamp=18101)
        expired = await anext(self.watcher)
        self.assertFalse(expired.teaming_in_progress)
        self.broker.update(
            3,
            {"teaming": {"state": "InProgress:SecondaryRunning", "ts": 18102}},
            timestamp=18102,
        )
        new = await anext(self.watcher)
        teaming = present(new.teaming)
        self.assertEqual(teaming.team_id, "pair")
        self.assertIs(teaming.details[0], TeamingDetail.SECONDARY_RUNNING)
        self.assertTrue(new.teaming_in_progress)
        self.broker.update(4, {"teaming": None}, timestamp=18103)
        self.assertIsNone((await anext(self.watcher)).teaming)

    async def test_map_version_list_replaces_the_previous_robot_inventory(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1, reported={"pmaps": [{"a": "old"}, {"b": "other"}]}
        )
        first = await self.first
        self.assertTrue(first.has_map_version(MapVersion("b", "other")))
        self.broker.update(2, {"pmaps": [{"a": "new"}]})
        changed = await anext(self.watcher)
        self.assertFalse(changed.has_map_version(MapVersion("b", "other")))
        self.assertFalse(changed.has_map_version(MapVersion("a", "old")))
        self.assertTrue(changed.has_map_version(MapVersion("a", "new")))
        self.broker.update(3, {"pmaps": []})
        self.assertEqual((await anext(self.watcher)).map_versions, {})
        self.broker.update(4, {"pmaps": None})
        self.assertIsNone(
            (await anext(self.watcher)).has_map_version(MapVersion("a", "new"))
        )

    async def test_map_copy_and_share_types_update_independently(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1, reported={"pmapShare": {"copy": [1, 4], "share": [4]}}
        )
        initial = await self.first
        self.assertEqual(initial.map_copy_types, (1, 4))
        self.assertEqual(initial.map_share_types, (4,))
        self.broker.update(2, {"pmapShare": {"copy": []}})
        updated = await anext(self.watcher)
        self.assertEqual(updated.map_copy_types, ())
        self.assertEqual(updated.map_share_types, (4,))
        self.broker.update(3, {"pmapShare": {"share": None}})
        removed = await anext(self.watcher)
        self.assertIsNone(removed.map_share_types)
        self.assertEqual(removed.map_copy_types, ())

    async def test_offset_events_survive_partial_updates_until_replaced(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "tz": {
                    "events": [{"dt": 1, "off": 60}, {"dt": 101, "off": 120}]
                }
            },
        )
        initial = await self.first
        self.assertEqual(
            present(initial.local_time).utcoffset(), timedelta(hours=1)
        )
        self.broker.update(2, {"batPct": 80}, timestamp=101)
        changed = await anext(self.watcher)
        self.assertEqual(
            present(changed.local_time).utcoffset(), timedelta(hours=2)
        )
        self.assertIsNone(changed.next_offset_event_at)
        self.broker.update(
            3, {"tz": {"events": [{"dt": 10, "off": 330}]}}, timestamp=102
        )
        replaced = await anext(self.watcher)
        self.assertEqual(
            present(replaced.local_time).utcoffset(), timedelta(minutes=330)
        )
        self.broker.update(4, {"tz": None}, timestamp=103)
        self.assertIsNone((await anext(self.watcher)).local_time)

    async def test_lid_report_survives_bin_changes_until_removed(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1, reported={"lidOpen": False})
        self.assertIs((await self.first).lid_open, False)
        self.broker.update(2, {"lidOpen": True})
        self.assertIs((await anext(self.watcher)).lid_open, True)
        self.broker.update(3, {"bin": {"present": False}})
        state = await anext(self.watcher)
        self.assertIs(state.lid_open, True)
        self.assertIs(state.bin_present, False)
        self.broker.update(4, {"lidOpen": None})
        self.assertIsNone((await anext(self.watcher)).lid_open)

    async def test_mop_tank_switches_change_independently(self) -> None:
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1, reported={"mopReady": {"tankPresent": True, "lidClosed": True}}
        )
        initial = await self.first
        self.assertIsNone(initial.lid_open)
        self.assertTrue(present(initial.mop_readiness).lid_closed)
        self.broker.update(2, {"mopReady": {"lidClosed": False}})
        opened = present((await anext(self.watcher)).mop_readiness)
        self.assertFalse(opened.lid_closed)
        self.assertTrue(opened.tank_present)
        self.broker.update(3, {"mopReady": {"tankPresent": False}})
        removed = present((await anext(self.watcher)).mop_readiness)
        self.assertFalse(removed.tank_present)
        self.assertFalse(removed.lid_closed)

    async def test_robot_tank_and_dock_tank_change_independently(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "tankLvl": 80,
                "tankPresent": True,
                "dock": {"tankLvl": 56},
            },
        )
        initial = await self.first
        self.assertIs(initial.tank_present, True)
        self.assertIs(initial.tank_low, False)
        self.broker.update(2, {"tankLvl": 0})
        empty = await anext(self.watcher)
        self.assertIs(empty.tank_low, True)
        self.assertEqual(present(empty.dock).tank_level, 56)
        self.broker.update(3, {"dock": {"tankLvl": 100}})
        full_dock = await anext(self.watcher)
        self.assertEqual(full_dock.tank_level, 0)
        self.assertEqual(present(full_dock.dock).tank_level, 100)
        self.broker.update(4, {"tankPresent": False, "tankLvl": None})
        removed = await anext(self.watcher)
        self.assertIsNone(removed.tank_low)
        self.assertIs(removed.tank_present, False)

    async def test_partial_dock_update_keeps_other_tank_and_capabilities(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(
            2,
            {
                "dock": {
                    "known": True,
                    "cap": {"pw": 2},
                    "tankLvl": 40,
                    "gwTankLvl": 0,
                }
            },
        )
        first = await anext(self.watcher)
        self.broker.update(3, {"dock": {"tankLvl": 0}})
        updated = await anext(self.watcher)
        self.assertEqual(present(first.dock).tank_level, 40)
        dock = present(updated.dock)
        self.assertEqual(dock.tank_level, 0)
        self.assertEqual(dock.grey_water_level, 0)
        self.assertIn(DockCapability.FLUSH_SLUICE, dock.capabilities)

    async def test_bin_changes_recompute_evacuation_without_new_dock_report(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(
            2,
            {"dock": {"known": True, "state": 301}, "bin": {"present": True}},
        )
        ready = await anext(self.watcher)
        self.broker.update(3, {"bin": {"present": False}})
        removed = await anext(self.watcher)
        self.broker.update(4, {"bin": {"present": True}})
        replaced = await anext(self.watcher)
        self.assertIs(present(ready.dock).evacuation_mode, DockMode.READY)
        dock = present(removed.dock)
        self.assertIs(dock.evacuation_mode, DockMode.BIN_MISSING)
        self.assertIs(dock.state, DockState.READY)
        self.assertIs(present(replaced.dock).evacuation_mode, DockMode.READY)

    async def next_mission(self):
        return present((await anext(self.watcher)).mission)

    async def test_phase_change_clears_fault_while_code_is_retained(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "phase": "stuck",
                    "error": 2,
                }
            },
        )
        initial = present((await self.first).mission)
        fault = present(initial.fault)
        self.assertIs(fault.kind, FaultKind.STUCK)
        self.assertIs(fault.reason, FaultReason.BRUSHES_NEED_CLEANING)
        self.broker.update(2, {"cleanMissionStatus": {"phase": "run"}})
        resumed = await self.next_mission()
        self.assertEqual(resumed.error_code, 2)
        self.assertIsNone(resumed.fault)

    async def test_fatal_error_clears_without_clearing_a_start_refusal(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "error": 17,
                    "notReady": 7,
                }
            },
        )
        self.assertTrue(present((await self.first).mission).error_is_fatal)
        self.broker.update(2, {"cleanMissionStatus": {"error": 0}})
        cleared = await self.next_mission()
        self.assertIs(cleared.error_is_fatal, False)
        self.assertIs(cleared.readiness, ReadinessReason.BIN_MISSING)

    async def test_readiness_updates_keep_primary_and_conditional_reports_independent(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "notReady": 15,
                    "condNotReady": [231],
                    "error": 0,
                }
            },
        )
        initial = present((await self.first).mission)
        self.assertIs(initial.readiness, ReadinessReason.INSUFFICIENT_CHARGE)
        self.broker.update(2, {"cleanMissionStatus": {"notReady": 0}})
        changed = await self.next_mission()
        self.assertIs(changed.readiness, ReadinessReason.NONE)
        self.assertEqual(
            changed.conditional_readiness, (ReadinessReason.TANK_LOW,)
        )
        self.broker.update(3, {"cleanMissionStatus": {"condNotReady": []}})
        self.assertEqual((await self.next_mission()).conditional_readiness, ())
        self.broker.update(4, {"cleanMissionStatus": {"condNotReady": None}})
        cleared = await self.next_mission()
        self.assertIs(cleared.readiness, ReadinessReason.NONE)
        self.assertIsNone(cleared.conditional_readiness)
        self.assertEqual(cleared.error_code, 0)

    async def test_mission_clock_follows_snapshot_time_and_phase_changes(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(
            1,
            reported={
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "hmMidMsn",
                    "mssnStrtTm": 41,
                    "rechrgTm": 161,
                }
            },
        )
        initial = present((await self.first).mission)
        self.assertEqual(
            (initial.elapsed_minutes, initial.minutes_until_recharged), (0, 2)
        )
        self.broker.update(2, {"batPct": 40}, timestamp=101)
        later = await self.next_mission()
        self.assertEqual(
            (later.elapsed_minutes, later.minutes_until_recharged), (1, 1)
        )
        self.broker.update(
            3, {"cleanMissionStatus": {"phase": "run"}}, timestamp=120
        )
        self.assertIsNone((await self.next_mission()).minutes_until_recharged)
        self.broker.update(
            4,
            {"cleanMissionStatus": {"phase": "stop", "expireTm": 301}},
            timestamp=181,
        )
        paused = await self.next_mission()
        self.assertEqual(
            (paused.elapsed_minutes, paused.minutes_until_expiry), (2, 2)
        )

    async def test_drying_estimate_recomputed_on_updates_and_removed_on_interrupt(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(2, {"dock": {"pdState": 702, "pdEndTm": 400}})
        started = await anext(self.watcher)
        self.broker.update(3, {"batPct": 88}, timestamp=160)
        later = await anext(self.watcher)
        self.broker.update(4, {"dock": {"pdState": 706}}, timestamp=161)
        stopped = await anext(self.watcher)
        self.assertEqual(started.pad_dry_remaining, timedelta(minutes=5))
        self.assertEqual(later.pad_dry_remaining, timedelta(minutes=4))
        self.assertEqual(
            present(later.dock).pad_dry_ends_at,
            present(started.dock).pad_dry_ends_at,
        )
        self.assertIsNone(stopped.pad_dry_remaining)
        self.assertIsNone(present(stopped.dock).pad_dry_ends_at)

    async def test_resubscription_reads_missed_state(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.status(Status.SUBSCRIPTION_LOST)
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        next_state = asyncio.create_task(anext(self.watcher))
        await self.broker.snapshot(5)
        self.assertEqual((await next_state).version, 5)

    async def test_initial_subscription_failure_preserves_cause(self):
        error = PermissionError()
        self.broker.status(Status.SUBSCRIPTION_HALTED, error)
        with self.assertRaises(ConnectionError) as failed:
            await self.first
        self.assertIs(failed.exception.__cause__, error)
        self.assertTrue(self.broker.requests.empty())

    async def test_cancelled_subscription_ignores_late_updates(self):
        self.first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.first
        self.broker.update(4, {"batPct": 77})
        with self.assertRaises(StopAsyncIteration):
            await anext(self.watcher)

    async def test_disconnect_reason_survives_unrelated_reports_until_deleted(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1, reported={"lastDisconnect": 10001})
        self.assertEqual((await self.first).last_disconnect_code, 10001)
        self.broker.update(2, {"batPct": 50})
        self.assertEqual(
            (await anext(self.watcher)).last_disconnect_code, 10001
        )
        self.broker.update(3, {"lastDisconnect": None})
        self.assertIsNone((await anext(self.watcher)).last_disconnect_code)
        self.broker.update(4, {"lastDisconnect": True})
        with self.assertRaisesRegex(TypeError, "disconnect"):
            await anext(self.watcher)

    async def test_ordering_requires_a_version(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(None)
        with self.assertRaisesRegex(ValueError, "version"):
            await self.first

    async def test_reported_patch_omission_deletion_and_desired_only_update(
        self,
    ):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(
            2,
            {
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "phase": "run",
                    "nMssn": 4,
                    "missionId": "job",
                },
                "bin": {"present": True},
            },
        )
        previous = await anext(self.watcher)
        self.broker.update(3, {"batPct": 70}, desired=True)
        self.broker.update(
            4,
            {
                "cleanMissionStatus": {"phase": "charge"},
                "bin": None,
                "batPct": 0,
            },
        )
        state = await anext(self.watcher)
        self.assertEqual(state.robot_id, "vacuum")
        self.assertEqual(state.version, 4)
        self.assertEqual(state.battery_percent, 0)
        mission = present(state.mission)
        self.assertEqual(mission.number, 4)
        self.assertEqual(mission.phase, "charge")
        self.assertIsNone(state.bin_present)
        self.assertEqual(present(previous.mission).phase, "run")
        self.assertTrue(previous.bin_present)
        self.broker.update(5, {"cleanMissionStatus": {"missionId": None}})
        self.assertIsNone((await self.next_mission()).mission_id)

    async def test_gap_refresh_cannot_roll_back_the_observed_version(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(5, {"batPct": 30})
        read = asyncio.create_task(anext(self.watcher))
        await self.broker.snapshot(3)
        with self.assertRaisesRegex(ValueError, "older version"):
            await read

    async def test_version_gap_reads_authoritative_state(self):
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        await self.broker.snapshot(1)
        await self.first
        self.broker.update(3, {"batPct": 33})
        read = asyncio.create_task(anext(self.watcher))
        await self.broker.snapshot(4)
        state = await read
        self.assertEqual((state.version, state.battery_percent), (4, 80))
        self.assertIs(state.source, StateSource.GAP_REFRESH)
        self.broker.update(4, {"batPct": 44})
        self.broker.update(5, {"batPct": 55})
        patch = await anext(self.watcher)
        self.assertEqual(patch.battery_percent, 55)
        self.assertIs(patch.source, StateSource.PATCH)


class ClassicSubscription(unittest.IsolatedAsyncioTestCase):
    async def test_combined_layout_and_custom_prefix(self):
        (robot,) = read_inventory(
            {
                "robots": {
                    "mop": {"sku": "m610820", "password": "dummy", "cap": {}}
                }
            }
        ).robots
        broker = Broker()
        client = ShadowClient(broker, iot_topic_prefix="region/iot")
        topic = "region/iot/things/mop/shadow"
        async with aclosing(client.watch_current_state(robot)) as states:
            task = asyncio.create_task(anext(states))
            options = await broker.opened
            self.assertEqual(
                options.subscription_topic_filter, topic + "/update/accepted"
            )
            broker.status(Status.SUBSCRIPTION_ESTABLISHED)
            await broker.snapshot(7, topic=topic)
            self.assertEqual((await task).robot_id, "mop")
            broker.update(
                8,
                {
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "phase": "run",
                        "rechrgM": 8,
                    }
                },
            )
            self.assertEqual(
                present((await anext(states)).mission).minutes_until_recharged,
                0,
            )
        present(options.incoming_publish_listener)(
            IncomingPublishEvent(topic + "/update/accepted", b"invalid")
        )
        with self.assertRaises(StopAsyncIteration):
            await anext(states)


class WatchRobotShadows(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.broker: Broker
        self.client: ShadowClient
        self.named: AccountRobot
        self.shared: AccountRobot

    @override
    async def asyncSetUp(self) -> None:
        self.broker = Broker()
        self.client = ShadowClient(self.broker, iot_topic_prefix="region/iot")
        self.named, self.shared = read_inventory(
            {
                "robots": {
                    "combo": {
                        "sku": "Q5-test",
                        "password": "dummy",
                        "cap": {"ns": 1},
                    },
                    "mop": {"sku": "m610820", "password": "dummy", "cap": {}},
                }
            }
        ).robots

    async def start_watch[T](
        self, watcher: AsyncGenerator[T, None], topic: str
    ) -> asyncio.Task[T]:
        await self.enterAsyncContext(aclosing(watcher))
        first = asyncio.create_task(anext(watcher))
        options = await self.broker.opened
        self.assertEqual(
            options.subscription_topic_filter, topic + "/update/accepted"
        )
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        return first

    async def test_lifetime_tracks_independent_versions_and_resubscription(
        self,
    ):
        base = "region/iot/things/combo/shadow/name/"
        runtime = base + "ro-currentstate"
        stats = base + "ro-stats"
        counters = Broker()
        runtime_stream = self.broker.create_stream

        def open_stream(options: StreamingOperationOptions) -> Stream:
            if options.subscription_topic_filter == stats + "/update/accepted":
                return counters.create_stream(options)
            return runtime_stream(options)

        self.broker.create_stream = open_stream
        async with (
            asyncio.timeout(5),
            aclosing(self.client.watch_lifetime(self.named)) as updates,
        ):
            first = asyncio.create_task(anext(updates))
            await counters.opened
            counters.status(Status.SUBSCRIPTION_ESTABLISHED)
            await self.broker.snapshot(
                40, topic=stats, reported={"bbmssn": {"nMssn": 3}}
            )
            self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
            await self.broker.snapshot(
                7,
                topic=runtime,
                reported={"runtimeStats": {"hr": 1, "min": 5}},
            )
            initial = await first
            self.assertEqual(
                (initial.runtime_minutes, initial.cleaning_jobs), (65, 3)
            )

            self.broker.update(8, {"runtimeStats": {"min": 6}}, timestamp=105)
            latest = await anext(updates)
            self.assertEqual(latest.runtime_minutes, 66)
            self.assertEqual(
                latest.runtime_snapshot_at, datetime.fromtimestamp(105, UTC)
            )
            self.assertEqual(
                latest.statistics_snapshot_at, initial.statistics_snapshot_at
            )

            counters.status(Status.SUBSCRIPTION_LOST)
            self.broker.update(9, {"runtimeStats": {"min": 7}})
            counters.status(Status.SUBSCRIPTION_ESTABLISHED)
            pending = asyncio.create_task(anext(updates))
            await self.broker.snapshot(
                40, topic=stats, reported={"bbmssn": {"nMssn": 3}}
            )
            self.assertEqual((await pending).runtime_minutes, 67)
            counters.update(
                41,
                {
                    "bbmssn": {"nMssn": 4},
                    "mssnNavStats": {
                        "nMssn": 3,
                        "missionId": "prior",
                        "mTrk": 88,
                        "gLmk": 1,
                        "l_squal": 3,
                        "h_squal": 63,
                    },
                    "bbnav": {"aMtrack": 88, "nGoodLmrks": 1},
                },
            )
            changed = await anext(updates)
            self.assertEqual(
                (changed.runtime_minutes, changed.cleaning_jobs), (67, 4)
            )

            nav = present(changed.mission_navigation)
            self.assertEqual(nav.mission_number, 3)
            self.assertEqual(nav.mission_id, "prior")
            self.assertEqual(nav.high_surface_quality_percent, 63)
            self.assertEqual(present(changed.navigation).tracking_percent, 88)
            counters.update(43, {"bbmssn": {"nMssn": 6}})
            pending = asyncio.create_task(anext(updates))
            await self.broker.snapshot(
                44, topic=stats, reported={"bbmssn": {"nMssn": 7}}
            )
            self.assertEqual((await pending).cleaning_jobs, 7)
            counters.status(Status.SUBSCRIPTION_HALTED)
            with self.assertRaises(ConnectionError):
                await anext(updates)
        self.assertIsNone(self.broker.stream_ref())
        self.assertIsNone(counters.stream_ref())

    async def test_loss_releases_stream_while_consumer_is_paused(self):
        lost = asyncio.get_running_loop().create_future()
        client = ShadowClient(self.broker, lost=lost)
        states = client.watch_current_state(self.shared)
        topic = "$aws/things/mop/shadow"
        first = await self.start_watch(states, topic)
        await self.broker.snapshot(1, topic=topic)
        await first
        self.assertIsNotNone(self.broker.stream_ref())
        delivered = asyncio.Event()
        lost.add_done_callback(lambda _: delivered.set())
        lost.set_result(None)
        await delivered.wait()
        self.assertIsNone(self.broker.stream_ref())
        with self.assertRaises(ConnectionError):
            await anext(states)

    async def test_readiness_precheck_updates_keep_the_other_reported_field(
        self,
    ):
        topic = "region/iot/things/combo/shadow/name/rw-settings"
        settings = self.client.watch_settings(self.named)
        first = await self.start_watch(settings, topic)
        await self.broker.snapshot(
            1,
            topic=topic,
            reported={"precheck": {"readiness": 0, "readinessTm": 1800}},
        )
        self.assertIs((await first).readiness_precheck_enabled, False)
        self.broker.update(2, {"precheck": {"readiness": 1}})
        enabled = await anext(settings)
        self.assertIs(enabled.readiness_precheck_enabled, True)
        self.assertEqual(
            enabled.readiness_precheck_lead_time, timedelta(minutes=30)
        )
        self.broker.update(3, {"precheck": {"readinessTm": None}})
        changed = await anext(settings)
        self.assertIsNone(changed.readiness_precheck_lead_time)
        self.assertIs(changed.readiness_precheck_enabled, True)

    async def test_named_settings_preserve_nested_fields_and_ignore_desired(
        self,
    ):
        topic = "region/iot/things/combo/shadow/name/rw-settings"
        settings = self.client.watch_settings(self.named)
        first = await self.start_watch(settings, topic)
        await self.broker.snapshot(
            3,
            topic=topic,
            reported={
                "childLock": True,
                "padWetness": {"reusable": 2, "disposable": 1},
            },
        )
        initial = await first
        self.assertEqual((initial.robot_id, initial.version), ("combo", 3))
        self.broker.update(4, {"childLock": False}, desired=True)
        self.broker.update(5, {"padWetness": {"reusable": None}})
        changed = await anext(settings)
        self.assertEqual(changed.version, 5)
        self.assertIs(changed.child_lock, True)
        self.assertIs(initial.reusable_pad_wetness, PadWetness.MODERATE)
        self.assertIsNone(changed.reusable_pad_wetness)
        self.assertIs(changed.disposable_pad_wetness, PadWetness.DAMP)
        self.broker.update(6, {"childLock": False})
        self.assertIs((await anext(settings)).child_lock, False)

    async def test_shared_settings_resync_after_gap_and_reconnect(self):
        topic = "region/iot/things/mop/shadow"
        settings = self.client.watch_settings(self.shared)
        first = await self.start_watch(settings, topic)
        await self.broker.snapshot(
            1, topic=topic, reported={"padWetness": {"reusable": 2}}
        )
        self.assertEqual((await first).robot_id, "mop")
        self.broker.update(3, {"batPct": 41})
        refresh = asyncio.create_task(anext(settings))
        await self.broker.snapshot(
            4, topic=topic, reported={"padWetness": {"reusable": 1}}
        )
        self.assertIs((await refresh).reusable_pad_wetness, PadWetness.DAMP)
        self.broker.status(Status.SUBSCRIPTION_LOST)
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        refresh = asyncio.create_task(anext(settings))
        await self.broker.snapshot(6, topic=topic, reported={})
        self.assertIsNone((await refresh).reusable_pad_wetness)

    async def test_schedule_watch_reuses_maps_across_reports(self):
        topic = "region/iot/things/combo/shadow/name/rw-schedule"
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "user_pmapv_id": "u",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "Hall"}],
                        "zones": [{"id": "1", "name": "Desk"}],
                    },
                }
            ],
            robot_id="combo",
        )
        schedule = self.client.watch_schedule(
            self.named, smart_maps=iter(maps)
        )
        first = await self.start_watch(schedule, topic)

        def entries(kind: str) -> dict[str, object]:
            return {
                "cleanSchedule2": [
                    {
                        "enabled": True,
                        "type": 0,
                        "start": {"day": [1], "hour": 7, "min": 30},
                        "cmd": {
                            "pmap_id": "floor",
                            "user_pmapv_id": "u",
                            "regions": [{"region_id": "1", "type": kind}],
                        },
                    }
                ]
            }

        await self.broker.snapshot(1, topic=topic, reported=entries("rid"))
        (room_entry,) = present((await first).entries)
        (room,) = present(room_entry.command.targets)
        self.assertEqual(room.name, "Hall")
        self.broker.update(2, entries("zid"))
        (zone_entry,) = present((await anext(schedule)).entries)
        (zone,) = present(zone_entry.command.targets)
        self.assertEqual(zone.name, "Desk")

    async def test_schedule_replaces_entries_and_distinguishes_missing(
        self,
    ) -> None:
        topic = "region/iot/things/combo/shadow/name/rw-schedule"
        schedule = self.client.watch_schedule(self.named)
        first = await self.start_watch(schedule, topic)
        await self.broker.snapshot(
            7,
            topic=topic,
            reported={
                "cleanSchedule2": [
                    {
                        "enabled": True,
                        "type": 0,
                        # Soho simulator's named weekday schedule.
                        "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
                        "cmdStr": (
                            "{'command': 'start', 'params': {"
                            "'carpetBoost': true, 'gentleMode': 0, "
                            "'noAutoPasses': true, 'twoPass': false, "
                            "'vacHigh': false}}"
                        ),
                    }
                ]
            },
        )
        (entry,) = present((await first).entries)
        self.assertTrue(entry.enabled)
        self.assertIs(present(entry.command.parameters).two_pass, False)
        self.broker.update(8, {"cleanSchedule2": []}, desired=True)
        self.broker.update(9, {"cleanSchedule2": []})
        pending = await anext(schedule)
        self.assertTrue(pending.change_pending)
        self.assertEqual(pending.entries, (entry,))
        empty = await anext(schedule)
        self.assertFalse(empty.change_pending)
        self.assertEqual((empty.version, empty.entries), (9, ()))
        self.broker.update(10, {"cleanSchedule2": None}, desired=True)
        cleared = await anext(schedule)
        self.assertFalse(cleared.change_pending)
        self.assertEqual(cleared.entries, ())
        self.broker.update(11, {"cleanSchedule2": None})
        self.assertIsNone((await anext(schedule)).entries)

    async def test_cancel_during_get_leaves_crt_free_to_finish(self):
        settings = self.client.watch_settings(self.shared)
        first = await self.start_watch(
            settings, "region/iot/things/mop/shadow"
        )
        reply = await self.broker.requests.get()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        reply.set_exception(ConnectionError("late failure"))
        self.broker.update(2, {"padWetness": {"reusable": 1}})
        with self.assertRaises(StopAsyncIteration):
            await anext(settings)

    async def test_hardware_updates_preserve_other_board_revisions(self):
        topic = "region/iot/things/combo/shadow/name/ro-configinfo"
        hardware = self.client.watch_hardware(self.named)
        first = await self.start_watch(hardware, topic)
        await self.broker.snapshot(
            10,
            topic=topic,
            reported={
                "batteryType": "Li26",
                "hwPartsRev": {"mobBrd": 9, "NavBrd": 1},
            },
        )
        self.assertIs((await first).battery_type, BatteryType.LITHIUM_2600)
        self.broker.update(11, {"hwPartsRev": {"mobBrd": 0}})
        updated = await anext(hardware)
        self.assertEqual(updated.mobility_board_revision, 0)
        self.assertEqual(updated.navigation_board_revision, 1)
        self.assertIs(updated.battery_type, BatteryType.LITHIUM_2600)
        self.broker.update(12, {"batteryType": None})
        self.assertIsNone((await anext(hardware)).battery_type)

    async def test_component_updates_merge_and_clear_individual_versions(self):
        topic = "region/iot/things/combo/shadow/name/rw-software"
        software = self.client.watch_software(self.named)
        first = await self.start_watch(software, topic)
        await self.broker.snapshot(
            5,
            topic=topic,
            reported={
                "softwareVer": "main",
                "subModSwVer": {
                    "nav": "old",
                    "mob": "drive",
                    "parcels": {"model": "one"},
                },
            },
        )
        initial = await first
        self.broker.update(
            6,
            {
                "subModSwVer": {
                    "nav": "next",
                    "parcels": {"model": None, "extra": "two"},
                }
            },
        )
        updated = await anext(software)
        self.assertEqual(updated.version, "main")
        components = present(updated.components)
        self.assertEqual(components.mobility, "drive")
        self.assertEqual(components.navigation, "next")
        self.assertEqual(components.parcels, {"extra": "two"})
        self.assertEqual(present(initial.components).parcels, {"model": "one"})
        self.broker.update(7, {"subModSwVer": {"mob": None}})
        cleared = await anext(software)
        remaining = present(cleared.components)
        self.assertIsNone(remaining.mobility)
        self.assertEqual(remaining.navigation, "next")
        self.broker.update(8, {"subModSwVer": None})
        self.assertIsNone((await anext(software)).components)

    async def test_update_progress_is_separate_from_installed_version(self):
        topic = "region/iot/things/combo/shadow/name/rw-software"
        software = self.client.watch_software(self.named)
        first = await self.start_watch(software, topic)
        await self.broker.snapshot(
            1,
            topic=topic,
            reported={
                "softwareVer": "current",
                "deploymentState": 3,
                "deploymentId": "USER-one",
            },
        )
        self.assertIs(
            (await first).update_status, FirmwareUpdateStatus.DOWNLOADING
        )
        self.broker.update(2, {"deploymentState": 4}, desired=True)
        self.broker.update(3, {"deploymentState": 2})
        ready = await anext(software)
        self.assertIs(
            ready.update_status, FirmwareUpdateStatus.READY_TO_INSTALL
        )
        self.assertTrue(ready.update_user_initiated)
        self.broker.update(4, {"deploymentState": 99})
        failed = await anext(software)
        self.assertEqual(failed.update_error_code, 99)
        self.assertEqual(failed.version, "current")
        self.broker.update(5, {"deploymentState": 0, "deploymentId": None})
        idle = await anext(software)
        self.assertIs(idle.update_status, FirmwareUpdateStatus.IDLE)
        self.assertIsNone(idle.update_error_code)
        self.assertIsNone(idle.update_user_initiated)
        self.assertEqual(idle.version, "current")

    async def test_software_update_preserves_command_until_cleared(
        self,
    ) -> None:
        topic = "region/iot/things/combo/shadow/name/rw-software"
        software = self.client.watch_software(self.named)
        first = await self.start_watch(software, topic)
        # Soho reports request metadata without the corresponding values.
        await self.broker.snapshot(
            6648,
            topic=topic,
            timestamp=1565873907,
            reported={
                "softwareVer": "soho+22.52.0+fixture",
                "lastCommand": {"command": "ui", "event": "userPref"},
            },
            metadata={
                "softwareVer": {"timestamp": 1565873726},
                "lastSwUpdate": {"timestamp": 1558640514},
                "requestedSoftwareTimestamp": {"timestamp": 1565819418},
                "requestedSoftwareVersion": {"timestamp": 1565819418},
            },
        )
        initial = await first
        self.assertEqual(initial.robot_id, "combo")
        self.assertEqual(initial.version, "soho+22.52.0+fixture")
        self.assertIsNone(initial.last_updated_at)
        self.broker.update(
            6649,
            {"lastCommand": {"command": "start"}},
            desired=True,
            timestamp=1565873908,
        )
        self.broker.update(
            6650,
            {
                "softwareVer": "next",
                "lastSwUpdate": "2024-07-17 14:50:54+0000",
            },
            timestamp=1721235054,
        )
        updated = await anext(software)
        self.assertEqual(
            (updated.shadow_version, updated.version), (6650, "next")
        )
        self.assertEqual(
            updated.last_updated_at,
            datetime(2024, 7, 17, 14, 50, 54, tzinfo=UTC),
        )
        command = present(updated.last_command)
        self.assertIs(command.name, CommandName.USER_INTERFACE)
        self.assertIs(command.event, CommandEventType.USER_PREFERENCE)
        self.broker.update(6651, {"lastCommand": None}, timestamp=1721235055)
        self.assertIsNone((await anext(software)).last_command)

    async def test_shared_software_receives_reported_command(self):
        topic = "region/iot/things/mop/shadow"
        software = self.client.watch_software(self.shared)
        first = await self.start_watch(software, topic)
        await self.broker.snapshot(
            3,
            topic=topic,
            reported={"softwareVer": "installed", "lastCommand": {}},
        )
        self.assertIsNone((await first).last_command)
        self.broker.update(
            4,
            {
                "lastCommand": {
                    "command": "start",
                    "time": 0,
                    "initiator": "localApp",
                }
            },
        )
        report = await anext(software)
        self.assertEqual(report.version, "installed")
        command = present(report.last_command)
        self.assertEqual(command.name, "start")
        self.assertEqual(command.timestamp, datetime(1970, 1, 1, tzinfo=UTC))
        self.assertEqual(command.initiator, "local_app")

    async def test_connection_times_follow_only_their_own_reports(
        self,
    ) -> None:
        topic = "region/iot/things/combo/shadow/name/rw-constatus"
        reports = self.client.watch_connectivity(self.named)
        first = await self.start_watch(reports, topic)
        await self.broker.snapshot(
            4,
            topic=topic,
            reported={"connected": True, "connectedv2": 1},
            timestamp=91,
            metadata={
                "connected": {"timestamp": 80},
                "connectedv2": {"timestamp": 90},
            },
        )
        initial = await first
        self.assertEqual(
            initial.connection_updated_at, datetime.fromtimestamp(80, UTC)
        )
        self.assertEqual(
            initial.presence_updated_at, datetime.fromtimestamp(90, UTC)
        )
        self.broker.update(
            5,
            {"connectedv2": 0},
            timestamp=96,
            metadata={"connectedv2": {"timestamp": 95}},
        )
        changed = await anext(reports)
        self.assertIs(changed.present, False)
        self.assertIs(changed.connected, True)
        self.assertEqual(
            changed.last_signal_at, datetime.fromtimestamp(95, UTC)
        )
        self.assertEqual(
            changed.presence_updated_at, datetime.fromtimestamp(95, UTC)
        )
        self.assertEqual(
            changed.connection_updated_at, datetime.fromtimestamp(80, UTC)
        )
        self.broker.update(6, {"connected": None}, timestamp=97)
        cleared = await anext(reports)
        self.assertIsNone(cleared.connected)
        self.assertIsNone(cleared.connection_updated_at)
        self.assertEqual(
            cleared.last_signal_at, datetime.fromtimestamp(95, UTC)
        )
        self.assertEqual(
            cleared.presence_updated_at, datetime.fromtimestamp(95, UTC)
        )
        self.broker.update(8, {"connected": True}, timestamp=98)
        refresh = asyncio.create_task(anext(reports))
        await self.broker.snapshot(
            9,
            topic=topic,
            reported={"connected": True},
            metadata={"connected": {"timestamp": 99}},
        )
        fresh = await refresh
        self.assertEqual(
            fresh.connection_updated_at, datetime.fromtimestamp(99, UTC)
        )
        self.assertIsNone(fresh.presence_updated_at)

    async def test_connection_and_presence_can_change_independently(self):
        topic = "region/iot/things/mop/shadow"
        reports = self.client.watch_connectivity(self.shared)
        first = await self.start_watch(reports, topic)
        await self.broker.snapshot(
            4, topic=topic, reported={"connected": True, "connectedv2": 1}
        )
        initial = await first
        self.assertIs(initial.present, True)
        self.assertIsNone(initial.last_signal_at)
        self.broker.update(5, {"connectedv2": 0})
        changed = await anext(reports)
        self.assertIs(changed.connected, True)
        self.assertIs(changed.present, False)
        self.broker.update(6, {"connected": 0, "connectedv2": None})
        cleared = await anext(reports)
        self.assertIs(cleared.connected, False)
        self.assertIsNone(cleared.present)
        self.broker.update(7, {"connected": None, "connectedv2": True})
        presence = await anext(reports)
        self.assertIsNone(presence.connected)
        self.assertIs(presence.present, True)

    async def test_named_connectivity_without_a_reported_switch(self):
        topic = "region/iot/things/combo/shadow/name/rw-constatus"
        reports = self.client.watch_connectivity(self.named)
        first = await self.start_watch(reports, topic)
        await self.broker.snapshot(1, topic=topic, reported={})
        self.assertIsNone((await first).connected)


class TimelineRequests(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.broker: Broker
        self.requests: asyncio.Queue[tuple[str, dict[str, int], int, bool]]
        self.client: ControlClient
        self.robot: AccountRobot
        self.base: str

    @override
    async def asyncSetUp(self) -> None:
        self.broker = Broker()
        self.requests = asyncio.Queue()
        self.client = ControlClient(self, robot_topic_prefix="region/robot")
        (self.robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "s910020",
                        "password": "dummy",
                        "cap": {"tLine": 2},
                    }
                }
            }
        ).robots
        self.base = "region/robot/things/unit/mission/timeline"

    async def publish(
        self, topic: str, payload: bytes, *, qos: int, retain: bool
    ) -> None:
        self.requests.put_nowait((topic, json.loads(payload), qos, retain))

    async def start(self, maps: Iterable[SmartMap] = ()):
        task = asyncio.create_task(
            self.client.mission_timeline(
                self.robot, reports=self.broker, timeout=5, smart_maps=maps
            )
        )
        options = await self.broker.opened
        self.assertEqual(
            options.subscription_topic_filter, self.base + "/report"
        )
        self.assertTrue(self.requests.empty())
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        topic, request, qos, retain = await self.requests.get()
        self.assertEqual(
            (topic, qos, retain), (self.base + "/request", 1, False)
        )
        self.assertEqual(set(request), {"timelineRequestId"})
        token = request["timelineRequestId"]
        self.assertIs(type(token), int)
        self.assertGreater(token, 0)
        self.assertLess(token, 2**31)
        return task, token

    def report(
        self,
        token: int | str | None,
        topic: str | None = None,
        /,
        **fields: object,
    ) -> None:
        if token is not None:
            fields["timelineRequestId"] = token
        present(self.broker.opened.result().incoming_publish_listener)(
            IncomingPublishEvent(
                topic or self.base + "/report",
                json.dumps({"ver": "2.12.3", **fields}).encode(),
            )
        )

    async def read_timeline(self, **fields: object) -> None:
        self.broker = Broker()
        task, token = await self.start()
        self.report(token, nMssn=1, **fields)
        await task

    async def test_coverage_rejects_malformed_measurements(self):
        for field, value in (
            ("area", False),
            ("passArea", 1.5),
            ("totalArea", "4"),
        ):
            zone = {
                "pmapId": "floor",
                "pmapvId": "v",
                "zid": "3",
                field: value,
            }
            event = {
                "type": "zone",
                "ts": 0,
                "ets": 5,
                "zone": zone,
            }
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(TypeError, "area coverage"),
            ):
                await self.read_timeline(finEvents=[event])

    async def test_invalid_polygon_coordinates_are_not_silently_dropped(self):
        for point, error in (([1], ValueError), ([True, 2], TypeError)):
            polygon = {
                "pmapId": "floor",
                "pmapvId": "v",
                "rid": "3",
                "poly": [[point]],
            }
            with self.subTest(point=point), self.assertRaises(error):
                await self.read_timeline(
                    event=[{"type": "poly", "poly": polygon}]
                )

    async def test_report_distinguishes_current_planned_and_finished(self):
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Kitchen"}],
                        "zones": [{"id": "3", "name": "Table"}],
                    },
                }
            ],
            robot_id="unit",
        )
        task, token = await self.start(maps)
        self.report(token + 1, nMssn=9)
        self.report(str(token), nMssn=10)
        self.report(token, "other/mission/timeline/report", nMssn=11)
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        version = {"pmapId": "floor", "pmapvId": "v"}
        self.report(
            token,
            nMssn=12,
            ver="2.5.0",
            cmd={"command": "start"},
            finEvents=[
                {
                    "type": "room",
                    "ts": 0,
                    "ets": 60,
                    "room": {**version, "rid": "3", "status": 0},
                },
                {"type": "pause", "ts": 10, "ets": 20},
            ],
            event=[
                {
                    "type": "travel",
                    "ts": 60,
                    "travel": {**version, "dest": "zone", "zid": "3"},
                }
            ],
            futureEvents=[
                {"type": "zone", "zone": {**version, "zid": "3"}},
                {"type": "room", "room": {**version, "rid": "3"}},
            ],
        )
        timeline = await task
        self.assertTrue(self.requests.empty())
        self.assertEqual(
            (timeline.robot_id, timeline.number, timeline.version),
            ("unit", 12, "2.5.0"),
        )
        self.assertEqual(present(timeline.command).name, "start")
        (visit,) = present(timeline.visits)
        self.assertEqual(visit.name, "Kitchen")
        self.assertEqual(visit.net_elapsed, timedelta(seconds=50))
        (current,) = present(timeline.current_events)
        self.assertEqual(current.started_at, datetime.fromtimestamp(60, UTC))
        travel = present(current.travel)
        self.assertIs(travel.destination, TravelDestination.ZONE)
        self.assertEqual(travel.name, "Table")
        future = present(timeline.future_events)
        self.assertEqual([e.name for e in future], ["Table", "Kitchen"])
        self.assertIsNone(future[0].started_at)

    async def test_pushed_report_does_not_answer_a_timeline_request(
        self,
    ) -> None:
        # The same mission can be published without a request ID.
        task, token = await self.start()
        self.report(
            None, nMssn=108, event=[{"type": "start", "ts": 1643362180}]
        )
        self.report(
            token, nMssn=108, event=[{"type": "fin", "ts": 1643363259}]
        )
        report = await task
        (event,) = present(report.current_events)
        self.assertEqual(event.kind, "fin")
        self.assertEqual(
            event.started_at, datetime.fromtimestamp(1643363259, UTC)
        )
        self.assertTrue(self.requests.empty())

    async def test_timeline_survives_one_reader_cancelling(self) -> None:
        first, token = await self.start()
        second = asyncio.create_task(
            self.client.mission_timeline(
                self.robot, reports=self.broker, timeout=5
            )
        )
        # Complete the first reader's cancellation before the report arrives.
        _ = first.cancel()
        _ = await asyncio.gather(first, return_exceptions=True)
        self.assertTrue(first.cancelled())
        self.report(
            token,
            nMssn=142,
            ver="2.5.0",
            mission_id="morning-run",
            cmd={"command": "start", "favorite_id": "morning"},
            event=[{"type": "fin"}],
        )
        timeline = await second
        self.assertEqual(timeline.mission_id, "morning-run")
        self.assertEqual(present(timeline.command).favorite_id, "morning")
        self.assertTrue(self.requests.empty())

    async def test_lost_subscription_fails_without_resending(self):
        task, _ = await self.start()
        cause = OSError("disconnected")
        self.broker.status(Status.SUBSCRIPTION_LOST, cause)
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        with self.assertRaises(ConnectionError) as failed:
            await task
        self.assertIs(failed.exception.__cause__, cause)
        self.assertTrue(self.requests.empty())

    async def test_timeout_before_subscription_and_cancellation_after_publish(
        self,
    ):
        with self.assertRaises(TimeoutError):
            await self.client.mission_timeline(
                self.robot, reports=self.broker, timeout=0
            )
        self.broker.status(Status.SUBSCRIPTION_ESTABLISHED)
        self.assertTrue(self.requests.empty())
        self.broker = Broker()
        task, token = await self.start()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.report(token, nMssn=3)

    async def test_capability_required_before_publishing(self):
        cases: tuple[CapabilityFields, ...] = ({}, {"tLine": 1}, {"tLine": 0})
        for cap in cases:
            (robot,) = read_inventory(
                {
                    "robots": {
                        "unit": {
                            "sku": "i710020",
                            "password": "dummy",
                            "cap": cap,
                        }
                    }
                }
            ).robots
            with self.assertRaises(ValueError):
                await self.client.mission_timeline(
                    robot, reports=self.broker, timeout=1
                )
        self.assertFalse(self.broker.opened.done())
        self.assertTrue(self.requests.empty())

    def test_event_lists_distinguish_absent_and_empty(self):
        report: TimelineReport = {
            "ver": "2.12.3",
            "nMssn": 0,
            "event": [],
            "finEvents": [],
        }
        timeline = parse_mission_timeline(report, robot_id="unit")
        self.assertEqual(timeline.current_events, ())
        self.assertEqual(timeline.visits, ())
        self.assertIsNone(timeline.future_events)
