"""Cloud shadow GETs with a controlled MQTT transport."""

import asyncio
import json
import unittest
from collections.abc import Coroutine, Mapping
from concurrent.futures import Future
from datetime import UTC, datetime
from functools import cached_property
from typing import Never

from awscrt.mqtt_request_response import (
    RequestOptions,
    Response,
    StreamingOperationOptions,
)

from roombapy_cloud import ShadowRejected
from roombapy_cloud.account import parse_account_robots
from roombapy_cloud.client import ShadowClient
from roombapy_cloud.commands import AreaType
from roombapy_cloud.discovery import parse_robot_services
from roombapy_cloud.shadows import BatteryType, ShadowSnapshot
from roombapy_cloud.sku import SkuType
from tests.assertions import present
from tests.fixtures import MISSION_STATUS

(MOP,) = parse_account_robots(
    {"robots": {"mop": {"sku": "m610820", "password": "dummy"}}}
)


class Transport:
    def __init__(self) -> None:
        self.requests: asyncio.Queue[
            tuple[RequestOptions, Future[Response]]
        ] = asyncio.Queue()

    def create_stream(self, _options: StreamingOperationOptions, /) -> Never:
        raise AssertionError("Shadow request tests must not subscribe")

    def make_request(self, options: RequestOptions) -> Future[Response]:
        options.validate()
        reply: Future[Response] = Future()
        self.requests.put_nowait((options, reply))
        return reply


class ShadowReads(unittest.IsolatedAsyncioTestCase):
    @cached_property
    def transport(self) -> Transport:
        return Transport()

    @cached_property
    def client(self) -> ShadowClient:
        return ShadowClient(self.transport)

    async def assert_invalid_report(
        self,
        read: Coroutine[object, object, object],
        reported: Mapping[str, object],
        error: type[Exception],
    ) -> None:
        payload = json.dumps(
            {"timestamp": 1, "state": {"reported": reported}}
        ).encode()
        task = asyncio.create_task(read)
        request, reply = await self.transport.requests.get()
        reply.set_result(
            Response(request.publish_topic + "/accepted", payload)
        )
        with self.assertRaises(error):
            await task

    async def test_invalid_map_type_codes_cannot_match_integer_types(self):
        for types in ([True], ["1"], 1):
            with self.subTest(types=types):
                await self.assert_invalid_report(
                    self.client.current_state("unit"),
                    {"pmapShare": {"copy": types}},
                    TypeError,
                )

    async def test_boolean_maintenance_runtime_is_not_a_minute(self):
        item = {
            "date": "2022-01-14",
            "runtime": True,
            "distance": 0,
            "months": 0,
            "notified": False,
        }
        await self.assert_invalid_report(
            self.client.lifetime(MOP),
            {"preventativeMaintenance": {"bin": item}},
            TypeError,
        )

    async def test_invalid_robot_water_reports(self):
        cases: list[tuple[dict[str, object], type[Exception]]] = [
            ({"tankLvl": -1}, ValueError),
            ({"tankLvl": 101}, ValueError),
            ({"tankLvl": False}, TypeError),
            ({"tankPresent": "false"}, TypeError),
            ({"frAllowed": 2}, ValueError),
        ]
        for reported, error in cases:
            with self.subTest(reported=reported):
                await self.assert_invalid_report(
                    self.client.unnamed_shadow("unit"), reported, error
                )

    async def test_invalid_lid_report_is_not_treated_as_open(self):
        await self.assert_invalid_report(
            self.client.current_state("unit"), {"lidOpen": "false"}, TypeError
        )

    async def test_discovered_iot_prefix_routes_both_shadow_layouts(self):
        # San Marino v324 do_service_discovery, create_topic and do_mqtt_connection.
        services = parse_robot_services(
            {
                "mqtt": "broker.example",
                "httpBase": "https://robot.example",
                "iotTopics": "region/iot",
                "irbtTopics": "region/robot",
                "svcDeplId": "deployment",
                "discoveryTTL": 900,
            }
        )
        self.assertEqual(services.mqtt_host, "broker.example")
        self.assertEqual(services.http_base, "https://robot.example")
        self.assertEqual(services.deployment_id, "deployment")
        self.assertEqual(services.robot_topic_prefix, "region/robot")
        self.assertEqual(services.ttl_seconds, 900)
        client = ShadowClient(
            self.transport, iot_topic_prefix=services.iot_topic_prefix
        )
        for read, expected in (
            (client.unnamed_shadow, "region/iot/things/robot/shadow/get"),
            (
                client.settings,
                "region/iot/things/robot/shadow/name/rw-settings/get",
            ),
        ):
            task = asyncio.create_task(read("robot"))
            request, reply = await self.transport.requests.get()
            self.assertEqual(request.publish_topic, expected)
            self.assertEqual(
                request.subscription_topic_filters,
                [expected + "/accepted", expected + "/rejected"],
            )
            reply.set_result(
                Response(
                    expected + "/accepted",
                    b'{"timestamp":1,"state":{"reported":{"childLock":true}}}',
                )
            )
            result = await task
            self.assertEqual(result.robot_id, "robot")

    async def test_invalid_discovery_prefix_does_not_subscribe(self):
        for prefix in ("", "region/+", "#"):
            self.assertRaises(
                ValueError,
                ShadowClient,
                self.transport,
                iot_topic_prefix=prefix,
            )
        self.assertTrue(self.transport.requests.empty())

    async def test_hardware_uses_configinfo_or_shared_shadow(self):
        for ns, suffix in ((1, "/name/ro-configinfo"), (0, "")):
            (robot,) = parse_account_robots(
                {
                    "robots": {
                        "unit": {
                            "sku": "Q5-test",
                            "password": "dummy",
                            "cap": {"ns": ns},
                        }
                    }
                }
            )
            task = asyncio.create_task(self.client.hardware(robot))
            request, reply = await self.transport.requests.get()
            topic = f"$aws/things/unit/shadow{suffix}/get"
            self.assertEqual(request.publish_topic, topic)
            payload = {
                "timestamp": 1,
                "version": 7,
                "state": {
                    "desired": {"batteryType": "nimh"},
                    "reported": {
                        "batteryType": "F12432832P",
                        "hwPartsRev": {
                            "mobBrd": 7,
                            "NavBrd": 0,
                            "navSerialNo": "private",
                        },
                        "wifiSwVer": "wifi-1",
                    },
                },
            }
            reply.set_result(
                Response(topic + "/accepted", json.dumps(payload).encode())
            )
            hardware = await task
            self.assertIs(hardware.battery_type, BatteryType.F12432832P)
            self.assertEqual(hardware.mobility_board_revision, 7)
            self.assertEqual(hardware.navigation_board_revision, 0)
            self.assertEqual(hardware.wifi_software_version, "wifi-1")
            self.assertEqual(hardware.robot_id, "unit")
            self.assertEqual(hardware.shadow_version, 7)
            self.assertNotIn("private", repr(hardware))

    async def test_sapphire_schedule_shadow(self):
        task = asyncio.create_task(self.client.schedule("robot"))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/robot/shadow/name/rw-schedule/get"
        self.assertEqual(request.publish_topic, topic)
        reply.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":1,"state":{"reported":{"cleanSchedule2":[]}}}',
            )
        )
        schedule = await task
        self.assertEqual(schedule.robot_id, "robot")
        self.assertEqual(schedule.entries, ())

    async def test_last_command_uses_reported_software_group_or_shared_shadow(
        self,
    ):
        # Sapphire cloud_manager groups lastCommand and softwareVer under 0x40.
        for ns, suffix in ((1, "/name/rw-software"), (0, "")):
            (robot,) = parse_account_robots(
                {
                    "robots": {
                        "unit": {
                            "sku": "Q5-test",
                            "password": "dummy",
                            "cap": {"ns": ns},
                        }
                    }
                }
            )
            task = asyncio.create_task(self.client.last_command(robot))
            request, reply = await self.transport.requests.get()
            topic = f"$aws/things/unit/shadow{suffix}/get"
            self.assertEqual(request.publish_topic, topic)
            payload: ShadowSnapshot = {
                "timestamp": 99,
                "state": {
                    "desired": {"lastCommand": {"command": "dock"}},
                    "reported": {
                        "lastCommand": {
                            "command": "start",
                            "time": 0,
                            "initiator": "localApp",
                            "pmap_id": "map",
                            "user_pmapv_id": "edited",
                            "ordered": 0,
                            "regions": [
                                {"region_id": "3", "type": "rid"},
                                {"region_id": "3", "type": "zid"},
                            ],
                        }
                    },
                },
            }
            reply.set_result(
                Response(topic + "/accepted", json.dumps(payload).encode())
            )
            command = present(await task)
            self.assertEqual(command.name, "start")
            self.assertEqual(
                command.timestamp, datetime(1970, 1, 1, tzinfo=UTC)
            )
            self.assertEqual(command.initiator, "local_app")
            self.assertIs(command.ordered, False)
            self.assertEqual(command.user_map_version_id, "edited")
            self.assertEqual(
                [area.kind for area in present(command.targets)],
                [AreaType.ROOM, AreaType.ZONE],
            )

    async def test_connectivity_uses_reported_state_in_both_layouts(self):
        for ns, suffix in ((1, "/name/rw-constatus"), (0, "")):
            (robot,) = parse_account_robots(
                {
                    "robots": {
                        "unit": {
                            "sku": "Q5-test",
                            "password": "dummy",
                            "cap": {"ns": ns},
                        }
                    }
                }
            )
            task = asyncio.create_task(self.client.connectivity(robot))
            request, reply = await self.transport.requests.get()
            topic = f"$aws/things/unit/shadow{suffix}/get"
            self.assertEqual(request.publish_topic, topic)
            payload: ShadowSnapshot = {
                "timestamp": 101,
                "version": 9,
                "state": {
                    "reported": {"connected": False},
                    "desired": {"connected": True},
                },
            }
            reply.set_result(
                Response(topic + "/accepted", json.dumps(payload).encode())
            )
            state = await task
            self.assertIs(state.connected, False)
            self.assertIsNone(state.present)
            self.assertEqual((state.robot_id, state.version), ("unit", 9))
            self.assertEqual(state.timestamp, datetime.fromtimestamp(101, UTC))

    async def test_lifetime_joins_named_shadows_by_robot(self):
        (robot,) = parse_account_robots(
            {
                "robots": {
                    "unit": {
                        "sku": "c710020",
                        "password": "dummy",
                        "cap": {"ns": 1},
                    }
                }
            }
        )
        task = asyncio.create_task(self.client.lifetime(robot))
        for name, timestamp, reported in (
            (
                "ro-currentstate",
                101,
                {"runtimeStats": {"hr": 26, "min": 15, "sqft": 43}},
            ),
            (
                "ro-stats",
                104,
                {
                    "bbrun": {"nScrubs": 13, "nEvacs": 63},
                    "bbchg": {"nChgOk": 38, "nKnockoffs": 22, "nChatters": 3},
                    "bbchg3": {"avgMin": 136, "nAvail": 300, "hOnDock": 883},
                    "bbmssn": {"nMssn": 124, "aMssnM": 36},
                },
            ),
        ):
            request, reply = await self.transport.requests.get()
            topic = f"$aws/things/unit/shadow/name/{name}/get"
            self.assertEqual(request.publish_topic, topic)
            payload = {
                "timestamp": timestamp,
                "state": {"reported": reported},
            }
            reply.set_result(
                Response(topic + "/accepted", json.dumps(payload).encode())
            )
        totals = await task
        self.assertEqual(totals.robot_id, "unit")
        self.assertEqual(
            totals.runtime_snapshot_at, datetime.fromtimestamp(101, UTC)
        )
        self.assertEqual(
            totals.statistics_snapshot_at, datetime.fromtimestamp(104, UTC)
        )
        self.assertEqual(totals.runtime_minutes, 1575)
        self.assertEqual(totals.area_sqft, 4300)
        self.assertEqual(totals.cleaning_jobs, 124)
        self.assertEqual(totals.average_minutes_per_job, 36)
        self.assertEqual(totals.dirt_events, 13)
        self.assertEqual(totals.evacuations, 63)
        self.assertEqual(totals.completed_charges, 38)
        self.assertEqual(totals.average_charge_minutes, 136)
        self.assertEqual(totals.dockings, 300)
        self.assertEqual(totals.docked_hours, 883)
        self.assertEqual(totals.dock_knockoffs, 22)
        self.assertEqual(totals.dock_contact_chatter_events, 3)

    async def test_rejected_statistics_does_not_return_partial_lifetime(self):
        task = asyncio.create_task(self.client.lifetime("unit"))
        request, reply = await self.transport.requests.get()
        reply.set_result(
            Response(
                request.publish_topic + "/accepted",
                b'{"timestamp":1,"state":{"reported":{"runtimeStats":{"hr":2,"min":3}}}}',
            )
        )
        request, reply = await self.transport.requests.get()
        self.assertEqual(
            request.publish_topic, "$aws/things/unit/shadow/name/ro-stats/get"
        )
        reply.set_result(
            Response(request.publish_topic + "/rejected", b'{"code":403}')
        )
        with self.assertRaises(ShadowRejected) as caught:
            await task
        self.assertEqual(caught.exception.code, 403)
        self.assertTrue(self.transport.requests.empty())

    async def test_lifetime_on_a_single_shadow(self):
        task = asyncio.create_task(self.client.lifetime(MOP))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/mop/shadow/get"
        self.assertEqual(request.publish_topic, topic)
        reply.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":10,"state":{"reported":{"bbrun":{"hr":13,"min":43,"sqft":38},"bbmssn":{"nMssn":35}}}}',
            )
        )
        totals = await task
        self.assertEqual(
            totals.runtime_snapshot_at, totals.statistics_snapshot_at
        )
        self.assertEqual(totals.runtime_minutes, 823)
        self.assertEqual(totals.area_sqft, 3800)
        self.assertEqual(totals.cleaning_jobs, 35)
        self.assertIsNone(totals.evacuations)

    async def test_shared_current_state_preserves_zero_disconnect_reason(self):
        (robot,) = parse_account_robots(
            {
                "robots": {
                    "mop": {"sku": "m610820", "password": "dummy", "cap": {}}
                }
            }
        )
        task = asyncio.create_task(self.client.current_state(robot))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/mop/shadow/get"
        self.assertEqual(request.publish_topic, topic)
        reply.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":1,"state":{"reported":{"lastDisconnect":0}}}',
            )
        )
        self.assertEqual((await task).last_disconnect_code, 0)

    async def test_single_shadow_robot(self):
        # Constructed from San Marino v324 buildShadowUpdate and cleantrack keys.
        task = asyncio.create_task(self.client.unnamed_shadow("mop"))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/mop/shadow/get"
        self.assertEqual(request.publish_topic, topic)
        payload: ShadowSnapshot = {
            "timestamp": 123,
            "state": {
                "reported": {
                    "sku": "m6-test",
                    "connected": True,
                    "softwareVer": "installed",
                    "batPct": 72,
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "phase": "run",
                        "nMssn": 14,
                    },
                    "childLock": False,
                },
                "desired": {"childLock": True},
            },
        }
        reply.set_result(
            Response(topic + "/accepted", json.dumps(payload).encode())
        )
        shadow = await task
        self.assertEqual(shadow.robot_id, "mop")
        for item in (
            shadow.identity,
            shadow.connectivity,
            shadow.software,
            shadow.current_state,
            shadow.settings,
        ):
            self.assertEqual(item.robot_id, "mop")
        self.assertIs(shadow.identity.sku_type, SkuType.SAN_MARINO)
        self.assertIs(shadow.connectivity.connected, True)
        self.assertEqual(shadow.software.version, "installed")
        self.assertEqual(shadow.current_state.battery_percent, 72)
        self.assertEqual(present(shadow.current_state.mission).number, 14)
        self.assertIsNone(shadow.current_state.bin_full)
        self.assertIs(shadow.settings.child_lock, False)
        self.assertEqual(
            shadow.settings.timestamp, shadow.current_state.timestamp
        )
        self.assertTrue(self.transport.requests.empty())

    async def test_unnamed_identity_and_named_software(self):
        # Sapphire cloud_manager assigns sku to group 2 and softwareVer to 0x40.
        task = asyncio.create_task(self.client.identity("robot"))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/robot/shadow/get"
        self.assertEqual(request.publish_topic, topic)
        reply.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":1,"state":{"reported":{"sku":"R960020"}}}',
            )
        )
        identity = await task
        self.assertEqual(identity.robot_id, "robot")
        self.assertEqual(identity.sku, "R960020")
        self.assertIs(identity.sku_type, SkuType.LAREDO)

        task = asyncio.create_task(self.client.software("robot"))
        request, reply = await self.transport.requests.get()
        topic = "$aws/things/robot/shadow/name/rw-software/get"
        self.assertEqual(request.publish_topic, topic)
        reply.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":2,"state":{"reported":{"softwareVer":"installed"}}}',
            )
        )
        software = await task
        self.assertEqual(software.robot_id, "robot")
        self.assertEqual(software.version, "installed")
        self.assertGreater(software.timestamp, identity.timestamp)

    async def test_concurrent_gets_and_out_of_order_responses(self):
        state = asyncio.create_task(self.client.current_state("vacuum"))
        request, first = await self.transport.requests.get()
        settings = asyncio.create_task(self.client.settings("mop"))
        other, second = await self.transport.requests.get()
        topic = "$aws/things/vacuum/shadow/name/ro-currentstate/get"
        other_topic = "$aws/things/mop/shadow/name/rw-settings/get"
        self.assertEqual(request.publish_topic, topic)
        self.assertEqual(other.publish_topic, other_topic)
        self.assertNotEqual(request.correlation_token, other.correlation_token)
        self.assertEqual(
            json.loads(request.payload),
            {"clientToken": request.correlation_token},
        )
        self.assertEqual(
            request.subscription_topic_filters,
            [topic + "/accepted", topic + "/rejected"],
        )
        self.assertEqual(
            [
                (path.topic, path.correlation_token_json_path)
                for path in request.response_paths
            ],
            [
                (topic + "/accepted", "clientToken"),
                (topic + "/rejected", "clientToken"),
            ],
        )
        second.set_result(
            Response(
                other_topic + "/accepted",
                b'{"timestamp":2,"state":{"reported":{"childLock":false}}}',
            )
        )
        preferences = await settings
        self.assertEqual(preferences.robot_id, "mop")
        self.assertIs(preferences.child_lock, False)
        self.assertFalse(state.done())
        first.set_result(
            Response(
                topic + "/accepted",
                b'{"timestamp":1,"state":{"reported":{"batPct":0}}}',
            )
        )
        snapshot = await state
        self.assertEqual(snapshot.robot_id, "vacuum")
        self.assertEqual(snapshot.battery_percent, 0)

    async def test_mismatched_robot_cannot_supply_state(self):
        task = asyncio.create_task(self.client.current_state("vacuum"))
        _, reply = await self.transport.requests.get()
        reply.set_result(
            Response(
                "$aws/things/mop/shadow/name/ro-currentstate/get/accepted",
                b'{"timestamp":1,"state":{"reported":{"batPct":50}}}',
            )
        )
        with self.assertRaisesRegex(ValueError, "topic"):
            await task

    async def test_rejection_omits_service_message(self):
        task = asyncio.create_task(self.client.current_state("vacuum"))
        request, reply = await self.transport.requests.get()
        reply.set_result(
            Response(
                request.publish_topic + "/rejected",
                b'{"code":403,"message":"private detail"}',
            )
        )
        with self.assertRaises(ShadowRejected) as caught:
            await task
        self.assertEqual(caught.exception.code, 403)
        self.assertNotIn("private detail", str(caught.exception))

    async def test_cancelled_wait_allows_late_transport_completion(self):
        task = asyncio.create_task(self.client.settings("vacuum"))
        _, reply = await self.transport.requests.get()
        self.assertTrue(task.cancel())
        with self.assertRaises(asyncio.CancelledError):
            await task
        reply.set_exception(TimeoutError())

    async def test_transport_failure_propagates(self):
        task = asyncio.create_task(self.client.settings("vacuum"))
        _, reply = await self.transport.requests.get()
        reply.set_exception(ConnectionError("disconnected"))
        with self.assertRaises(ConnectionError):
            await task

    async def test_thing_name_cannot_redirect_subscription(self):
        for name in ("", "+", "bad/name", "#"):
            with self.assertRaises(ValueError):
                await self.client.current_state(name)
        self.assertTrue(self.transport.requests.empty())


class ShadowShutdown(unittest.TestCase):
    def test_late_failure_on_last_loop_iteration(self):
        transport = Transport()
        client = ShadowClient(transport)

        async def cancel_request():
            task = asyncio.create_task(client.settings("vacuum"))
            _, reply = await transport.requests.get()
            self.assertTrue(task.cancel())
            with self.assertRaises(asyncio.CancelledError):
                await task
            return reply

        errors: list[dict[str, object]] = []
        loop = asyncio.new_event_loop()
        loop.set_exception_handler(lambda _, context: errors.append(context))
        try:
            reply = loop.run_until_complete(cancel_request())
            reply.set_exception(ConnectionError("late failure"))
            loop.call_soon(loop.stop)
            loop.run_forever()
        finally:
            loop.close()
        del reply
        self.assertEqual(errors, [])
