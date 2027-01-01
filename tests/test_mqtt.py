"""Exercise the account client against a private loopback Mosquitto broker."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import socket
import unittest
from calendar import Day
from contextlib import aclosing, redirect_stdout
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, assert_type, cast, override
from unittest.mock import patch

import awscrt.mqtt as mqtt
import httpx

from roombapy_cloud import (
    Action,
    ActionState,
    BinDetection,
    BinType,
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    CommandName,
    Control,
    CurrentState,
    DockControl,
    IntervalKind,
    MapVersion,
    MissionCycle,
    MissionInitiator,
    MissionOutcome,
    MissionPhase,
    NavigationStrategy,
    ObstacleAvoidance,
    PadWetness,
    PassOverlap,
    ReasonCode,
    RobotOmission,
    RobotSchedule,
    RobotSettings,
    RobotVoice,
    RoombaCloudAuthError,
    RoombaCloudClient,
    RoombaCloudConnectionError,
    ScheduledAreas,
    ScheduledCleaning,
    ScheduleType,
    SelectionIssueKind,
    StaleSelectionError,
    StateSource,
    SuctionLevel,
)
from roombapy_cloud._broker import Broker
from roombapy_cloud.cli import _show
from roombapy_cloud.commands import AreaType, CommandPayload, read_command
from roombapy_cloud.docks import DockMode, DockState
from roombapy_cloud.faults import FaultReason
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.households import parse_households
from roombapy_cloud.missions import (
    DockReturnReason,
    MissionFlag,
    PolygonTarget,
    TimelineErrorType,
)
from roombapy_cloud.pads import PadCategory
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.shadows import FirmwareUpdateOrigin
from tests.assertions import present
from tests.fixtures import (
    LEWIS_FAVORITE_START,
    MISSION,
    MISSION_108,
    MISSION_STATUS,
    login_response,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from roombapy_cloud._broker import Authorization, BrokerToken
    from roombapy_cloud.account import (
        AccountRobot,
        CapabilityFields,
        LoginPayload,
    )
    from roombapy_cloud.commands import CommandRegion
    from roombapy_cloud.estimates import TimeEstimateReport
    from roombapy_cloud.maps import MapRecord, Room
    from tests.publisher import ShadowPublication


class StateOutput(TypedDict):
    battery_percent: int | None
    bin_full: bool | None
    tank_level: int | None
    source: str


class StateLine(TypedDict):
    name: str | None
    state: StateOutput | None
    error: str | None


QOS = mqtt.QoS.AT_LEAST_ONCE
HOST = "127.0.0.1"


@unittest.skipUnless(
    shutil.which("mosquitto"), "Install Mosquitto for MQTT integration"
)
class BrokerTests(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.paths: list[str] = []
        self.connections: list[str] = []
        self.interruptions: list[Callable[[], None]] = []
        self.drop_next_get: bool = False
        self.shadow_requested: asyncio.Event = asyncio.Event()
        self.timeline_requests: list[str] = []
        self.response_overrides: dict[str, object] = {}
        self.timeline: dict[str, object] = {
            "ver": "2.12.3",
            "nMssn": 7,
            "event": [{"type": "fin"}],
        }
        self.process: asyncio.subprocess.Process
        self.server: mqtt.Connection
        self.messages: asyncio.Queue[tuple[str, dict[str, object]]]
        self.shadow_reads: list[str]
        self.shadow_reports: dict[str, dict[str, object]]
        self.reported: dict[str, object]
        self.responses: dict[str, object]
        self.tokens: list[BrokerToken]
        self.version: int
        self.reject_history: bool
        self.client: RoombaCloudClient
        self.first: AccountRobot
        self.second: AccountRobot

    @override
    async def asyncSetUp(self) -> None:
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            port = cast("object", sock.getsockname()[1])
            assert isinstance(port, int)
        # Mosquitto 2.0+ binds command-line listeners to loopback only.
        self.process = await asyncio.create_subprocess_exec(
            "mosquitto", "-p", str(port), stderr=asyncio.subprocess.PIPE
        )
        self.addAsyncCleanup(self.stop_broker)
        startup: list[str] = []
        async with asyncio.timeout(5):
            while line := await present(self.process.stderr).readline():
                startup.append(line.decode(errors="replace"))
                if b" running" in line:
                    break
            else:
                code = await self.process.wait()
                self.fail(
                    f"Mosquitto failed to start (exit {code}):\n"
                    + "".join(startup)
                )

        self.server = mqtt.Connection(mqtt.Client(), HOST, port, "simulator")
        await asyncio.wrap_future(self.server.connect())
        self.addAsyncCleanup(self.close_server)
        self.messages = asyncio.Queue()
        self.shadow_reads = []
        self.shadow_reports = {}
        self.reported = {"batPct": 76}
        self.version = 1
        loop = asyncio.get_running_loop()

        def receive(topic: str, payload: bytes, **_kwargs: object) -> None:
            if topic.endswith("/get"):
                self.shadow_reads.append(topic)
                drop = self.drop_next_get
                self.drop_next_get = False
                _ = loop.call_soon_threadsafe(self.shadow_requested.set)
                if drop:
                    return
                data = {
                    "state": {
                        "reported": self.shadow_reports.get(
                            topic, self.reported
                        )
                    },
                    "timestamp": 1700000000,
                    "version": self.version,
                    "clientToken": json.loads(payload)["clientToken"],
                }
                self.server.publish(topic + "/accepted", json.dumps(data), QOS)
            elif topic.endswith("/mission/timeline/request"):
                self.timeline_requests.append(topic)
                report = {
                    **self.timeline,
                    "timelineRequestId": json.loads(payload)[
                        "timelineRequestId"
                    ],
                }
                self.server.publish(
                    topic.removesuffix("request") + "report",
                    json.dumps(report),
                    QOS,
                )
            elif topic.endswith(("/cmd", "/update")):
                body = cast("dict[str, object]", json.loads(payload))
                loop.call_soon_threadsafe(
                    self.messages.put_nowait, (topic, body)
                )
                if topic.endswith("/update") and "clientToken" in body:
                    self.server.publish(topic + "/accepted", payload, QOS)

        subscribed, _ = self.server.subscribe("test/#", QOS, receive)
        await asyncio.wrap_future(subscribed)

        def local_connection(
            host: str, group: Authorization, interrupted: Callable[..., None]
        ) -> mqtt.Connection:
            self.assertEqual(host, "broker.example")
            self.connections.append(group.client_id)
            connection = mqtt.Connection(
                mqtt.Client(),
                HOST,
                port,
                group.client_id,
                on_connection_interrupted=interrupted,
            )
            self.interruptions.append(lambda: interrupted(connection))
            return connection

        self.enterContext(
            patch("roombapy_cloud._broker._connection", local_connection)
        )
        responses = cast(
            "dict[str, object]",
            json.loads(
                (
                    Path(__file__).parents[1] / "examples" / "responses.json"
                ).read_text()
            ),
        )
        endpoints = cast(
            "dict[str, object]", responses["/v1/discover/endpoints"]
        )
        deployments = cast(
            "dict[str, dict[str, object]]", endpoints["deployments"]
        )
        deployments["demo"].update(
            mqtt="broker.example",
            iotTopics="test/iot",
            irbtTopics="test/robots",
        )
        self.responses = responses
        floor = cast("list[MapRecord]", responses["/v1/downstairs/pmaps"])[0]
        floor["user_pmapv_id"] = "edited"
        assert "active_pmapv_details" in floor
        floor["active_pmapv_details"]["active_pmapv"] = {
            "last_user_pmapv_id": "previous"
        }
        robot_data = cast("LoginPayload", responses["/v2/login"])["robots"][
            "downstairs"
        ]
        assert "cap" in robot_data and robot_data["cap"] is not None
        robot_data["cap"].update(odoa=2, multiPass=2, sched=1, tLine=2)
        self.tokens = [
            {
                "client_id": "group-one",
                "iot_token": "dummy",
                "iot_signature": "dummy",
                "iot_authorizer_name": "demo",
                "devices": ["upstairs", "downstairs"],
                "expires": 2147483647,
            }
        ]
        login = cast("dict[str, object]", responses["/v2/login"])
        login["connection_tokens"] = self.tokens

        self.reject_history = False

        def respond(request: httpx.Request) -> httpx.Response:
            self.paths.append(request.url.path)
            if self.reject_history and request.url.path.endswith(
                "/missionhistory"
            ):
                return httpx.Response(
                    403, json={"errorType": "AspenError.AuthenticationFailed"}
                )
            if request.url.path in self.response_overrides:
                return httpx.Response(
                    200, json=self.response_overrides[request.url.path]
                )
            return httpx.Response(200, json=responses[request.url.path])

        http = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.MockTransport(respond))
        )
        self.client = await self.enterAsyncContext(
            RoombaCloudClient("demo@example.org", "dummy", http=http)
        )
        self.first, self.second = await self.client.robots()
        self.assertEqual(self.connections, [])

    async def close_server(self):
        await asyncio.wrap_future(self.server.disconnect())

    async def stop_broker(self):
        if self.process.returncode is None:
            self.process.terminate()
        await self.process.wait()

    async def publish_shadow_update(
        self,
        state: dict[str, object],
        version: int,
        *,
        base: str = "test/iot/things/downstairs/shadow",
    ) -> None:
        update = {
            "state": state,
            "version": version,
            "timestamp": 1700000000 + version,
        }
        sent, _ = self.server.publish(
            base + "/update/accepted", json.dumps(update), QOS
        )
        await asyncio.wrap_future(sent)

    async def connect_team(self):
        await self.client.disconnect()
        cast("LoginPayload", self.responses["/v2/login"])["robots"][
            "upstairs"
        ].update(sku="m610020", cap={"team": 1})
        await self.client.connect()
        ((vacuum, mop),) = await self.client.teaming_pairs()
        return vacuum, mop

    async def test_watch_team_follows_both_robots_across_group_renewal(self):
        vacuum, mop = await self.connect_team()
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_team(vacuum, mop)) as updates,
        ):
            first = await anext(updates)
            self.assertEqual(first.vacuum_state.battery_percent, 76)
            self.assertEqual(first.mop_state.battery_percent, 76)
            self.tokens[0].update(
                client_id="new-primary",
                devices=["downstairs"],
                expires=2147484000,
            )
            self.tokens.append(
                {
                    **self.tokens[0],
                    "client_id": "new-secondary",
                    "devices": ["upstairs"],
                }
            )
            self.shadow_reports = {
                "test/iot/things/downstairs/shadow/get": {"batPct": 48},
                "test/iot/things/upstairs/shadow/get": {"batPct": 0},
            }
            with patch("roombapy_cloud.session.time", return_value=2147483648):
                async for pair in updates:
                    if (
                        pair.vacuum_state.battery_percent,
                        pair.mop_state.battery_percent,
                    ) == (48, 0):
                        break
                else:
                    self.fail("Team watch stopped during credential renewal")
            self.assertCountEqual(
                self.connections, ["group-one", "new-primary", "new-secondary"]
            )
            self.assertEqual(self.paths.count("/v2/login"), 3)

    async def test_watch_team_tracks_both_robots_and_stops_on_disconnect(self):
        with self.assertRaises(ValueError):
            self.client.watch_team(self.first, self.second)
        self.assertFalse(self.connections)
        vacuum, mop = await self.connect_team()
        primary = "test/iot/things/downstairs/shadow"
        secondary = "test/iot/things/upstairs/shadow"
        self.shadow_reports[primary + "/get"] = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "cycle": "none",
                "notReady": 0,
            },
            "teaming": {
                "teamId": "same",
                "ts": 1700000000,
                "state": "InProgress",
            },
        }
        self.shadow_reports[secondary + "/get"] = {"batPct": 70}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_team(vacuum, mop)) as updates,
        ):
            initial = await anext(updates)
            self.assertTrue(initial.primary_ready)
            self.assertIsNone(initial.matching_team_ids)
            self.assertIsNone(initial.mop_connection)
            self.assertEqual(initial.mop_state.battery_percent, 70)
            for topic, report in (
                (
                    secondary,
                    {"teaming": {"teamId": "same", "state": "Success"}},
                ),
                (primary, {"cleanMissionStatus": {"cycle": "clean"}}),
            ):
                update = {
                    "state": {"reported": report},
                    "timestamp": 1700000001,
                    "version": 2,
                }
                future, _ = self.server.publish(
                    topic + "/update/accepted", json.dumps(update), QOS
                )
                await asyncio.wrap_future(future)
                changed = await anext(updates)
                self.assertIs(changed.matching_team_ids, True)
                self.assertIs(changed.primary_ready, topic == secondary)
                self.assertEqual(changed.mop_state.battery_percent, 70)
                self.assertFalse(changed.mop_state.teaming_in_progress)
                self.assertTrue(changed.vacuum_state.teaming_in_progress)
            waiting = asyncio.create_task(anext(updates, None))
            await self.client.disconnect()
            self.assertIsNone(await waiting)
        self.assertTrue(self.messages.empty())

    async def test_replacement_pack_restarts_only_its_own_cycle_count(
        self,
    ) -> None:
        # Construct a pack change using the Classic battery information fields.
        self.reported = {
            "batInfo": {"mDate": "2021-6-21", "cCount": 30},
            "bbchg": {"nChgOk": 56},
            "bbchg3": {"nAvail": 194},
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_hardware(self.first)) as updates,
        ):
            initial = await anext(updates)
            self.assertEqual(initial.battery_charge_cycles, 30)
            pack = {"mDate": "2024-3-9", "cCount": 0}
            self.reported["batInfo"] = pack
            await self.publish_shadow_update(
                {"reported": {"batInfo": pack}}, 2
            )
            replacement = await anext(updates)
            self.assertEqual(replacement.battery_charge_cycles, 0)
            self.assertEqual(
                replacement.battery_manufactured_on, date(2024, 3, 9)
            )
            self.assertEqual(
                initial.battery_manufactured_on, date(2021, 6, 21)
            )
        totals = await self.client.lifetime(self.first)
        self.assertEqual(totals.completed_charges, 56)
        self.assertEqual(totals.dockings, 194)

    async def test_identity_keeps_reported_and_sold_as_skus_separate(
        self,
    ) -> None:
        # Construct an AssetInfo override on the Classic identity shadow.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "i410020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1},
                }
            },
        }
        (robot,) = await self.client.robots(refresh=True)
        self.reported = {"sku": "i410020", "cap": {"ns": 1, "maps": 3}}
        self.paths.clear()
        initial = await self.client.identity(robot)
        self.assertIs(robot.capabilities.supports_dirt_count_without_map, True)
        self.assertIs(
            initial.capabilities.supports_dirt_count_without_map, True
        )
        self.assertEqual(initial.product_sku, "i410020")
        self.assertIsNone(initial.sold_as_sku)
        self.assertIs(initial.capabilities.supports_persistent_maps, True)
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_identity(robot)) as reports,
        ):
            self.assertEqual(await anext(reports), initial)
            await self.publish_shadow_update(
                {"reported": {"soldAsSku": "i510020"}}, 2
            )
            sold = await anext(reports)
            self.assertEqual(sold.shadow_version, 2)
            self.assertEqual(sold.sku, "i410020")
            self.assertEqual(sold.sold_as_sku, "i510020")
            self.assertEqual(sold.product_sku, "i510020")
            self.assertEqual(
                present(sold.product_profile).category_id,
                "value-i-series-with-lapis",
            )
            self.assertEqual(sold.capabilities, initial.capabilities)
            await self.publish_shadow_update(
                {"reported": {"soldAsSku": ""}}, 3
            )
            cleared = await anext(reports)
            self.assertEqual(cleared.shadow_version, 3)
            self.assertEqual(cleared.sold_as_sku, "")
            self.assertEqual(cleared.product_sku, "i410020")
            self.assertEqual(
                present(cleared.product_profile).category_id, "value-i-series"
            )
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/downstairs/shadow/get"] * 2
        )
        self.assertEqual(self.paths, [])

    async def test_firmware_change_tracks_observations_not_install_time(
        self,
    ) -> None:
        self.reported = {
            "softwareVer": "v2.4.4",
            "lastSwUpdate": "2023-01-01 12:00:00+0000",
        }
        before = datetime.now(UTC)
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_firmware_changes(self.first)
            ) as changes,
        ):
            pending = asyncio.create_task(anext(changes))
            await self.shadow_requested.wait()
            await self.publish_shadow_update({"reported": {"soundVer": 1}}, 2)
            await self.publish_shadow_update(
                {"reported": {"softwareVer": None}}, 3
            )
            await self.publish_shadow_update(
                {"reported": {"softwareVer": "v2.4.6"}}, 4
            )
            change = await pending
            self.assertEqual(change.robot_id, "downstairs")
            self.assertEqual(change.previous_version, "v2.4.4")
            self.assertEqual(change.new_version, "v2.4.6")
            self.assertEqual(change.software.shadow_version, 4)
            self.assertEqual(
                change.software.last_updated_at,
                datetime(2023, 1, 1, 12, tzinfo=UTC),
            )
            self.assertLessEqual(before, change.observed_at)
            self.assertLessEqual(change.observed_at, datetime.now(UTC))
            await self.publish_shadow_update(
                {"reported": {"softwareVer": "v2.4.6"}}, 5
            )
            await self.publish_shadow_update(
                {"reported": {"softwareVer": "v2.4.4"}}, 6
            )
            rollback = await anext(changes)
            self.assertEqual(rollback.previous_version, "v2.4.6")
            self.assertEqual(rollback.new_version, "v2.4.4")
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/downstairs/shadow/get"]
        )
        self.assertTrue(self.messages.empty())

    async def test_language_deployment_keeps_installed_parcels(self) -> None:
        # LanguagePackV2 follows Classic's LANG path while the old pack is installed.
        self.reported = {
            "softwareVer": "installed",
            "subModSwVer": {"parcels": {"machine-learning-parcel": "model-1"}},
            "deploymentId": "LANG-private",
            "deploymentState": 3,
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_software(self.first)) as stream,
        ):
            initial = await anext(stream)
            self.assertIs(
                initial.update_origin, FirmwareUpdateOrigin.LANGUAGE_PACK
            )
            self.assertIs(initial.update_user_initiated, True)
            self.assertIn("LANG-private", repr(initial))
            await self.publish_shadow_update(
                {"reported": {"deploymentId": None, "deploymentState": 0}}, 2
            )
            idle = await anext(stream)
            self.assertIsNone(idle.update_origin)
            self.assertEqual(idle.version, "installed")
            self.assertEqual(
                present(idle.components).parcels,
                {"machine-learning-parcel": "model-1"},
            )

    async def test_cli_json_reads_reported_fields_without_writes(self) -> None:
        self.reported = {
            "softwareVer": "installed",
            "soundVer": 0,
            "subModSwVer": {"parcels": {"model": "1"}},
            "deploymentId": "LANG-private",
            "deploymentState": 3,
            "bbmssn": {"nMssn": 0},
            "schedHold": False,
            "cleanSchedule2": [
                {
                    "start": {"day": [1], "hour": 10, "min": 0},
                    "cmd": {"command": "start"},
                    "type": 0,
                    "enabled": True,
                }
            ],
        }
        async with asyncio.timeout(15):
            for command, expected in (
                ("software", '"parcels": {"model": "1"}'),
                ("lifetime", '"cleaning_jobs": 0'),
                ("schedule", '"local_time": "10:00"'),
                ("timeline", '"kind": "fin"'),
            ):
                output = io.StringIO()
                with self.subTest(command=command), redirect_stdout(output):
                    await _show(
                        self.client,
                        command,
                        robot_name="Downstairs",
                        json_output=True,
                    )
                    self.assertEqual(
                        json.loads(output.getvalue())["name"], "Downstairs"
                    )
                    self.assertIn(expected, output.getvalue())
                    self.assertNotIn("LANG-private", output.getvalue())
        self.assertTrue(self.messages.empty())

    async def test_cli_software_distinguishes_installed_firmware_and_update(
        self,
    ):
        self.reported = {
            "softwareVer": "installed",
            "soundVer": 0,
            "subModSwVer": {
                "nav": "navigation-installed",
                "parcels": {"machine-learning-parcel": "model-1"},
            },
            "deploymentId": "LANG-private",
            "deploymentState": 3,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            await _show(self.client, "software")
        result = output.getvalue()
        self.assertIn("Installed firmware installed", result)
        self.assertIn("Audio version 0", result)
        self.assertIn("Update status downloading", result)
        self.assertIn("Update origin language_pack", result)
        self.assertIn("Navigation  navigation-installed", result)
        self.assertIn("Parcel machine-learning-parcel  model-1", result)
        self.assertNotIn("LANG-private", result)
        self.assertTrue(self.messages.empty())

    async def test_audio_pack_is_independent_of_installed_firmware(
        self,
    ) -> None:
        # San Marino's integer field and Classic's decimal-string reader.
        self.reported = {"soundVer": 0, "softwareVer": "installed"}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_software(self.second)) as updates,
        ):
            initial = await anext(updates)
            self.assertEqual(initial.audio_version, 0)
            self.assertEqual(initial.version, "installed")
            for version, value, expected in (
                (2, "0012", 12),
                (3, -32768, None),
                (4, 7, 7),
            ):
                await self.publish_shadow_update(
                    {"reported": {"soundVer": value}},
                    version,
                    base="test/iot/things/upstairs/shadow",
                )
                changed = await anext(updates)
                self.assertEqual(changed.audio_version, expected)
                self.assertEqual(changed.version, "installed")
            self.assertTrue(self.messages.empty())

    async def test_reported_upload_settings_remain_independent(self) -> None:
        self.reported = {
            "country": "US",
            "imgUpload": 1,
            "noPP": False,
            "logUpload": 0,
            "mapUploadAllowed": True,
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_settings(self.first)) as stream,
        ):
            settings = await anext(stream)
            self.assertEqual(settings.country_code, "US")
            self.assertIs(settings.persistent_passes_disabled, False)
            self.assertIs(settings.log_upload_allowed, False)
            self.assertIs(settings.map_upload_allowed, True)
            await self.publish_shadow_update(
                {"reported": {"imgUpload": 0, "mapUploadAllowed": False}}, 2
            )
            changed = await anext(stream)
            self.assertIs(changed.map_upload_allowed, False)
            self.assertIs(changed.log_upload_allowed, False)
            self.assertTrue(self.messages.empty())

    async def test_action_reports_reuse_shared_and_supplied_snapshots(
        self,
    ) -> None:
        # Lewis and Soho simulator states with a constructed lock change.
        shared = "test/iot/things/downstairs/shadow/get"
        self.shadow_reports[shared] = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "phase": "stop",
                "nMssn": 234,
                "mssnM": 17,
            },
            "childLock": True,
        }
        report = await self.client.available_actions(self.first)
        self.assertTrue(report[Action.START].available)
        self.assertIs(report.child_lock, True)
        self.assertEqual(self.shadow_reads, [shared])

        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "j710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1},
                },
            },
        }
        (robot,) = await self.client.robots(refresh=True)
        base = "test/iot/things/downstairs/shadow/name/"
        current = base + "ro-currentstate/get"
        preferences = base + "rw-settings/get"
        self.shadow_reports[current] = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "nMssn": 593,
                "condNotReady": [],
            }
        }
        self.shadow_reports[preferences] = {"childLock": False}
        self.shadow_reads.clear()
        named = await self.client.available_actions(self.first)
        self.assertIs(named.child_lock, False)
        self.assertTrue(named[Action.START].available)
        self.assertFalse(named[Action.DOCK].available)
        self.assertCountEqual(self.shadow_reads, [current, preferences])

        state = present(named.state)
        settings = present(named.settings)
        self.shadow_reads.clear()
        self.paths.clear()
        supplied = await self.client.available_actions(
            self.first, state=state, settings=settings
        )
        self.assertIs(
            supplied[Action.START_MAPPING].state, ActionState.UNKNOWN
        )
        self.assertEqual(self.paths, [])
        self.assertIs(supplied.state, state)
        self.assertIs(supplied.settings, settings)
        self.assertIs(supplied.child_lock, False)
        self.assertFalse(supplied[Action.DOCK].available)
        self.assertEqual(self.shadow_reads, [])
        partial = await self.client.available_actions(robot, state=state)
        self.assertIs(partial.child_lock, False)
        self.assertEqual(self.shadow_reads, [preferences])
        self.shadow_reads.clear()
        partial = await self.client.available_actions(robot, settings=settings)
        self.assertFalse(partial[Action.DOCK].available)
        self.assertEqual(self.shadow_reads, [current])

    async def test_start_during_idle_charging_error_uses_the_reported_number(
        self,
    ) -> None:
        # Classic simulator chargingError followed by Sapphire code 104.
        charging = {
            **MISSION_STATUS,
            "phase": "chargingerror",
            "expireM": 90,
            "sqft": 0,
            "initiator": "localApp",
            "nMssn": 183,
        }
        self.reported = {"cleanMissionStatus": charging}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            initial = await anext(states)
            blocked = await self.client.available_actions(
                self.first, state=initial
            )
            (reason,) = blocked[Action.START].reasons
            self.assertIs(reason.code, ReasonCode.MISSION_FAULT)
            self.assertIs(
                present(initial.mission).readiness, ReadinessReason.NONE
            )

            numbered = {**charging, "error": 104}
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": numbered}}, 2
            )
            updated = await anext(states)
            actions = await self.client.available_actions(
                self.first, state=updated, settings=blocked.settings
            )
        self.assertTrue(actions[Action.START].available)
        mission = present(updated.mission)
        self.assertEqual(mission.error_code, 104)
        self.assertEqual(present(mission.fault).number, 4)
        self.assertTrue(self.messages.empty())

    async def test_action_report_keeps_conditional_codes_for_the_job(
        self,
    ) -> None:
        # Constructed from Sapphire's missing pad and carpet sensor checks.
        self.reported = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "condNotReady": [234, 271],
            },
            "dock": {"known": True, "cap": {"pw": 2}, "pwState": 601},
        }
        async with asyncio.timeout(8):
            actions = await self.client.available_actions(self.first)
            state = present(actions.state)
            job = await self.client.current_job(
                self.first, timeout=5, state=state
            )
        self.assertIs(job.state, state)
        self.assertEqual(len(self.shadow_reads), 1)
        status = present(job.mission)
        self.assertIs(status.readiness, ReadinessReason.NONE)
        self.assertEqual(status.conditional_not_ready_codes, (234, 271))
        (start,) = actions[Action.START].reasons
        self.assertIs(start.code, ReasonCode.CONDITIONAL_READINESS_REFUSES)
        self.assertEqual(
            start.conditional_readiness,
            (
                ReadinessReason.INVALID_PAD,
                ReadinessReason.FLOOR_TYPE_SENSOR_FAILURE,
            ),
        )
        for action in (Action.WASH_PAD, Action.FLUSH_SLUICE):
            (refusal,) = actions[action].reasons
            self.assertIs(refusal.code, ReasonCode.DOCK_INVALID_PAD)
            self.assertIs(refusal.readiness, ReadinessReason.INVALID_PAD)

    async def test_optional_services_on_separate_and_shared_shadows(
        self,
    ) -> None:
        response = login_response()
        response["robots"] = {
            "downstairs": {
                "sku": "j710020",
                "password": "dummy",
                "cap": {"ns": 1},
                "svcDeplId": "demo",
            },
            "upstairs": {
                "sku": "i710020",
                "password": "dummy",
                "cap": {"ns": 0},
                "svcDeplId": "demo",
            },
        }
        response["connection_tokens"] = [
            {
                "client_id": "services",
                "iot_token": "dummy",
                "iot_signature": "dummy",
                "iot_authorizer_name": "demo",
                "devices": ["downstairs", "upstairs"],
                "expires": 2147483647,
            }
        ]
        self.response_overrides["/v2/login"] = response
        named, shared = await self.client.robots(refresh=True)
        services = "test/iot/things/downstairs/shadow/name/ro-services"
        current = "test/iot/things/downstairs/shadow/name/ro-currentstate"
        legacy = "test/iot/things/upstairs/shadow"
        self.shadow_reports = {
            services + "/get": {
                "optFeats": {"odoaLite": {"enabled": False}},
                "smartHome": {"homeMonitoringAllowed": False},
            },
            current + "/get": {
                "svcEndpoints": {"svcDeplId": "reported-deployment"},
                "streamingVideoStatus": {"channel": "private-channel"},
            },
            legacy + "/get": {
                "optFeats": {"raas": {"enabled": True, "exp": 0}}
            },
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_services(named)) as stream,
        ):
            initial = await anext(stream)
            self.assertIs(initial.obstacle_avoidance_lite_enabled, False)
            self.assertIsNone(initial.subscription_enabled)
            self.assertIs(initial.home_monitoring_allowed, False)
            await self.publish_shadow_update(
                {
                    "reported": {
                        "optFeats": {"raas": {"enabled": False, "exp": 0}}
                    }
                },
                2,
                base=services,
            )
            changed = await anext(stream)
            self.assertIs(changed.subscription_enabled, False)
            self.assertIs(changed.home_monitoring_allowed, False)
            self.assertIs(changed.obstacle_avoidance_lite_enabled, False)
            self.assertEqual(changed.version, 2)
            subscription = await self.client.services(shared)
            self.assertIs(subscription.subscription_enabled, True)
            self.assertIsNone(subscription.home_monitoring_allowed)
            state = await self.client.state(named)
            self.assertEqual(
                state.service_deployment_id, "reported-deployment"
            )
            self.assertEqual(state.video_channel_suffix, "private-channel")
            self.assertIn("reported-deployment", repr(state))
            self.assertIn("private-channel", repr(state))
            self.assertCountEqual(
                self.shadow_reads, self.shadow_reports.keys()
            )
            self.assertTrue(self.messages.empty())

    async def test_shared_state_and_service_subscribers_are_independent(
        self,
    ) -> None:
        base = "test/iot/things/upstairs/shadow"
        self.reported = {
            "batPct": 76,
            "optFeats": {"odoaLite": {"enabled": False}},
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.second)) as states,
            aclosing(self.client.watch_services(self.second)) as services,
        ):
            self.assertEqual((await anext(states)).battery_percent, 76)
            self.assertIs(
                (await anext(services)).obstacle_avoidance_lite_enabled, False
            )
            await self.publish_shadow_update(
                {"reported": {"batPct": 75, "optFeats": {"odoaLite": None}}},
                2,
                base=base,
            )
            self.assertIsNone(
                (await anext(services)).obstacle_avoidance_lite_enabled
            )
            self.assertEqual((await anext(states)).battery_percent, 75)
            await services.aclose()
            for version, level in ((2, 40), (1, 30), (3, 74)):
                await self.publish_shadow_update(
                    {"reported": {"batPct": level}}, version, base=base
                )
            fresh = await anext(states)
            self.assertEqual((fresh.version, fresh.battery_percent), (3, 74))
            self.assertIs(fresh.source, StateSource.PATCH)

    async def test_account_states_preserve_success_when_a_robot_is_unrouted(
        self,
    ) -> None:
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "unavailable",
                },
                "upstairs": {
                    "sku": "R980020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                },
            },
        }
        first, second = await self.client.robots(refresh=True)
        base = "test/iot/things/upstairs/shadow"
        self.shadow_reports = {base + "/get": {"batPct": 0}}
        unavailable, available = await self.client.states()
        self.assertEqual(unavailable.robot, first)
        self.assertIsNone(unavailable.state)
        self.assertIsNotNone(unavailable.error)
        self.assertEqual(available.robot, second)
        self.assertEqual(present(available.state).battery_percent, 0)
        self.assertIsNone(available.error)
        self.assertEqual(available.coalesced, 0)
        self.assertEqual(self.shadow_reads, [base + "/get"])
        self.assertTrue(self.messages.empty())
        output = io.StringIO()
        with redirect_stdout(output):
            await _show(self.client, "state", json_output=True)
        failed, good = (
            cast("StateLine", json.loads(line))
            for line in output.getvalue().splitlines()
        )
        self.assertIsNone(failed["state"])
        self.assertIsNotNone(failed["error"])
        self.assertEqual(present(good["state"])["battery_percent"], 0)
        self.assertIsNone(good["error"])

    async def test_account_watch_attribution_coalescing_and_shutdown(
        self,
    ) -> None:
        primary = "test/iot/things/downstairs/shadow"
        secondary = "test/iot/things/upstairs/shadow"
        self.shadow_reports = {
            primary + "/get": {"batPct": 61},
            secondary + "/get": {"batPct": 74},
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_all()) as updates,
        ):
            initial = [await anext(updates), await anext(updates)]
            self.assertCountEqual(
                [
                    (item.robot, present(item.state).battery_percent)
                    for item in initial
                ],
                [(self.first, 61), (self.second, 74)],
            )
            for item in initial:
                self.assertIs(present(item.state).source, StateSource.SNAPSHOT)
                self.assertEqual(item.coalesced, 0)
            self.shadow_requested.clear()
            self.version = 5
            self.shadow_reports[primary + "/get"] = {"batPct": 0}
            # The version gap causes a GET after both prior patches have arrived.
            for version, level in ((2, 60), (3, 0), (5, 0)):
                await self.publish_shadow_update(
                    {"reported": {"batPct": level}}, version, base=primary
                )
            _ = await self.shadow_requested.wait()
            latest = await anext(updates)
            self.assertEqual(latest.robot, self.first)
            self.assertEqual(present(latest.state).battery_percent, 0)
            self.assertGreaterEqual(latest.coalesced, 1)
            await self.client.disconnect()
            self.assertIsNone(await anext(updates, None))

    async def test_read_watch_command_and_preference_share_one_session(self):
        async with asyncio.timeout(8):
            state = await self.client.state(self.first)
            self.assertEqual(state.battery_percent, 76)
            updates = self.client.watch(self.second)
            self.assertEqual((await anext(updates)).battery_percent, 76)
            base = "test/iot/things/upstairs/shadow"
            update = {
                "state": {"reported": {"batPct": 0}},
                "timestamp": 1700000001,
                "version": 2,
            }
            future, _ = self.server.publish(
                base + "/update/accepted", json.dumps(update), QOS
            )
            await asyncio.wrap_future(future)
            self.assertEqual((await anext(updates)).battery_percent, 0)
            await self.client.pause(self.first)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "pause")
            await self.client.set_preferences(self.second, edge_cleaning=False)
            self.assertEqual(
                await self.messages.get(),
                (base + "/update", {"state": {"desired": {"openOnly": True}}}),
            )
            self.assertEqual(self.connections, ["group-one"])
            waiting = asyncio.create_task(anext(updates, None))
            await self.client.disconnect()
            self.assertIsNone(await waiting)

    async def test_named_areas_keep_distinct_scopes_and_wire_versions(self):
        async with asyncio.timeout(8):
            (floor,) = await self.client.smart_maps(self.first)
            room = floor.room("Kitchen")
            zone = floor.zone("Table")
            await self.client.clean_rooms(self.first, [room])
            _, body = await self.messages.get()
            self.assertEqual(body["command"], "clean")
            self.assertEqual(body["pmapv_id"], "revision")
            self.assertEqual(body["regions"], [{"region_id": "3"}])
            self.assertEqual(body["ordered"], 0)

            areas = [zone, room]
            await self.client.clean_areas(self.first, areas, ordered=True)
            _, body = await self.messages.get()
            self.assertEqual(body["command"], "start")
            self.assertEqual(body["user_pmapv_id"], "edited")
            self.assertEqual(body["ordered"], 1)
            self.assertEqual(
                body["regions"],
                [
                    {"region_id": "3", "type": "zid"},
                    {"region_id": "3", "type": "rid"},
                ],
            )
            scheduled = ScheduledAreas.from_areas(areas)
            cleaning = Cleaning.for_areas(self.first, areas)
            self.assertEqual(scheduled.targets, cleaning.targets)
            self.assertEqual(
                [a.name for a in scheduled.targets], ["Table", "Kitchen"]
            )

    async def test_room_preferences_use_the_typed_area_command(self):
        async with asyncio.timeout(8):
            (floor,) = await self.client.smart_maps(self.first)
            room = floor.room(
                "Kitchen",
                preferences=CleaningPreferences(passes=CleaningPasses.SINGLE),
            )
            await self.client.clean_rooms(self.first, [room])
            _, body = await self.messages.get()
            self.assertEqual(body["command"], "start")
            self.assertEqual(
                body["regions"],
                [
                    {
                        "region_id": "3",
                        "type": "rid",
                        "params": {"twoPass": False, "noAutoPasses": True},
                    }
                ],
            )

    async def test_invalid_selections_never_open_command_connection(self):
        (floor,) = await self.client.smart_maps(self.first)
        cast("list[MapRecord]", self.responses["/v1/downstairs/pmaps"])[0][
            "active_pmapv_id"
        ] = "new"
        (other,) = await self.client.smart_maps(self.first)
        with self.assertRaises(ValueError):
            await self.client.clean_rooms(self.first, [])
        with self.assertRaises(TypeError):
            await self.client.clean_rooms(
                self.first, [cast("Room", cast("object", floor.zone("Table")))]
            )
        with self.assertRaises(ValueError):
            await self.client.clean_areas(
                self.first, [floor.room("Kitchen"), other.zone("Table")]
            )
        self.assertEqual(self.connections, [])

    async def test_history_uses_refreshed_map_and_team_support(self) -> None:
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"maps": 1, "team": 0},
                }
            },
        }
        (limited,) = await self.client.robots(refresh=True)
        self.paths.clear()
        (mission,) = await self.client.mission_history(
            self.first, resolve_names=True, include_reports=True
        )
        self.assertEqual(
            self.paths, ["/v1/downstairs/missionhistory", "/v1/evachistory"]
        )
        self.assertIsNone(present(mission.room_visits)[0].name)
        self.assertIsNone(mission.teaming_reports)

        del self.response_overrides["/v2/login"]
        _ = await self.client.robots(refresh=True)
        self.paths.clear()
        detail = await self.client.mission_detail(
            limited, mission, resolve_names=True, include_reports=True
        )
        self.assertEqual(
            self.paths, ["/v1/downstairs/pmaps", "/v1/downstairs/team/report"]
        )
        self.assertEqual(present(detail.room_visits)[0].name, "Kitchen")
        (team,) = present(detail.teaming_reports)
        self.assertEqual(team.primary.number, 42)
        self.assertIs(detail.evacuation_reports, mission.evacuation_reports)

    async def test_same_name_and_mission_number_across_broker_groups(
        self,
    ) -> None:
        # Two participants in the example floor, on different local dates.
        login = login_response()
        login["robots"] = {
            "downstairs": {
                "name": "Scout",
                "sku": "j715020",
                "svcDeplId": "demo",
                "password": "dummy",
                "cap": {"maps": 3, "pmaps": 5, "ns": 1},
            },
            "upstairs": {
                "name": "Scout",
                "sku": "m610820",
                "svcDeplId": "demo",
                "password": "dummy",
                "cap": {"maps": 3, "pmaps": 5, "ns": 0},
            },
        }
        login["connection_tokens"] = [
            {
                **self.tokens[0],
                "client_id": "vacuum",
                "devices": ["downstairs"],
            },
            {**self.tokens[0], "client_id": "mop", "devices": ["upstairs"]},
        ]
        self.response_overrides["/v2/login"] = login
        vacuum, mop = await self.client.robots(refresh=True)
        self.assertEqual((vacuum.name, mop.name), ("Scout", "Scout"))
        self.response_overrides["/v1/upstairs/pmaps"] = [
            {
                "pmap_id": "floor",
                "active_pmapv_id": "revision",
                "robot_ids": ["upstairs", "downstairs"],
                "active_pmapv_details": {
                    "regions": [{"id": "3", "name": "Kitchen"}],
                    "zones": [{"id": "3", "name": "Table"}],
                },
            }
        ]
        self.response_overrides["/v1/upstairs/missionhistory"] = [
            {
                **MISSION,
                "nMssn": 42,
                "startTime": 1699999940,
                "timestamp": 1700000000,
                "durationM": 1,
                "runM": 1,
                "timeline": {
                    "finEvents": [
                        {
                            "type": "zone",
                            "ts": 1699999940,
                            "ets": 1700000000,
                            "zone": {
                                "pmapId": "floor",
                                "pmapvId": "revision",
                                "zid": "3",
                                "status": 0,
                                "passCount": 1,
                            },
                        }
                    ]
                },
            }
        ]
        status = {**MISSION_STATUS, "nMssn": 42}
        self.shadow_reports = {
            "test/iot/things/downstairs/shadow/name/ro-currentstate/get": {
                "cleanMissionStatus": status,
                "tz": {"events": [{"dt": 0, "off": -300}]},
            },
            "test/iot/things/upstairs/shadow/get": {
                "cleanMissionStatus": status,
                "tz": {"events": [{"dt": 0, "off": 330}]},
            },
        }
        self.paths.clear()
        maps = await self.client.smart_maps(mop)
        history = await self.client.household_history(
            (mop, vacuum), smart_maps=iter(maps), resolve_names=True
        )
        self.assertFalse(history.partial)
        self.assertCountEqual(
            self.paths,
            [
                "/v1/upstairs/pmaps",
                "/v1/upstairs/missionhistory",
                "/v1/downstairs/missionhistory",
            ],
        )
        latest, earlier = history.missions
        self.assertEqual(
            (latest.robot.robot_id, earlier.robot.robot_id),
            ("downstairs", "upstairs"),
        )
        self.assertEqual(
            (latest.mission.number, earlier.mission.number), (42, 42)
        )
        (room,) = present(latest.mission.room_visits)
        (zone,) = present(latest.mission.zone_visits)
        self.assertEqual((room.room_id, room.name), ("3", "Kitchen"))
        self.assertEqual((zone.zone_id, zone.name), ("3", "Table"))
        (mop_zone,) = present(earlier.mission.zone_visits)
        self.assertEqual(mop_zone.name, "Table")
        self.assertEqual(mop_zone.version, zone.version)
        self.assertEqual(mop_zone.net_elapsed, timedelta(minutes=1))
        self.assertEqual(zone.net_elapsed, timedelta(minutes=4))

        async with asyncio.timeout(8):
            first, second = await self.client.states((mop, vacuum))
        self.assertEqual(self.connections, ["mop", "vacuum"])
        self.assertCountEqual(self.shadow_reads, self.shadow_reports.keys())
        east, west = present(first.state), present(second.state)
        self.assertEqual(
            present(east.local_time).isoformat(), "2023-11-15T03:43:20+05:30"
        )
        self.assertEqual(
            present(west.local_time).isoformat(), "2023-11-14T17:13:20-05:00"
        )
        self.assertIs(east.match_history(history).mission, earlier.mission)
        self.assertIs(west.match_history(history).mission, latest.mission)
        self.assertTrue(self.messages.empty())

    async def test_state_matches_history_after_the_start_clock_resets(
        self,
    ) -> None:
        # Sapphire mission 108 with a repeated counter and a second robot.
        reported = {
            **MISSION_STATUS,
            "nMssn": 108,
            "missionId": "saved-run",
            "mssnStrtTm": 0,
            "initiator": "none",
        }
        self.reported = {
            "cleanMissionStatus": {**reported, "missionId": "previous-run"}
        }
        self.timeline = {
            "ver": "2.5.0",
            "mission_id": "saved-run",
            "nMssn": 108,
            "event": [{"ts": 1643363259, "type": "fin"}],
        }
        row = {**MISSION_108, "missionId": "saved-run"}
        self.response_overrides["/v1/downstairs/missionhistory"] = [row]
        self.response_overrides["/v1/upstairs/missionhistory"] = [row]
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            initial = await anext(states)
            history = await self.client.household_history(
                (self.second, self.first)
            )
            stats = {"nMssn": 108, "missionId": "saved-run"}
            await self.publish_shadow_update(
                {"reported": {"mssnNavStats": stats}}, 2
            )
            interim = await anext(states)
            job = await self.client.current_job(
                self.first, state=interim, timeout=5
            )
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": reported}}, 3
            )
            state = await anext(states)
        self.assertIs(state.source, StateSource.PATCH)
        self.assertEqual(len(self.shadow_reads), 1)
        status = present(state.mission)
        self.assertIsNone(status.started_at)
        self.assertEqual(status.mission_id, "saved-run")
        self.assertIn("saved-run", repr(state))
        _, downstairs = history.missions
        self.assertFalse(initial.match_history(history).published)
        self.assertFalse(job.state.match_history(history).published)
        timeline = present(job.timeline)
        self.assertIs(
            timeline.match_history(history).mission, downstairs.mission
        )
        match = state.match_history(history)
        self.assertIs(match.mission, downstairs.mission)
        self.assertEqual(present(match.mission).cleaning_minutes, 17)

    async def test_watched_command_reuses_names_until_replacement(
        self,
    ) -> None:
        # Lewis 142 with Daredevil's string tag and decimal region IDs.
        tag = {"type": "tag", "region_id": "entry"}
        tagged = {
            **LEWIS_FAVORITE_START,
            "user_pmapv_id": "edited",
            "regions": [tag],
        }
        self.reported = {"lastCommand": tagged}
        self.paths.clear()
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_software(self.first, resolve_names=True)
            ) as updates,
        ):
            initial = present((await anext(updates)).last_command)
            self.assertEqual(initial.tag_ids, frozenset({"entry"}))
            self.assertEqual(initial.targets, ())
            self.assertEqual(self.paths, [])
            mixed = {
                **tagged,
                "regions": [
                    {"type": "zid", "region_id": "3"},
                    tag,
                    {"type": "rid", "region_id": "3"},
                ],
            }
            await self.publish_shadow_update(
                {"reported": {"lastCommand": mixed}}, 2
            )
            command = present((await anext(updates)).last_command)
            self.assertEqual(command.favorite_id, "morning")
            self.assertEqual(command.tag_ids, frozenset({"entry"}))
            self.assertEqual(
                [area.name for area in present(command.targets)],
                ["Table", "Kitchen"],
            )
            await self.publish_shadow_update({"reported": {"soundVer": 7}}, 3)
            report = await anext(updates)
            self.assertEqual(report.audio_version, 7)
            self.assertIs(report.last_command, command)
            await self.publish_shadow_update(
                {"reported": {"lastCommand": tagged}}, 4
            )
            self.assertEqual((await anext(updates)).last_command, initial)
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
        self.assertEqual(len(self.shadow_reads), 1)

        maps = await self.client.smart_maps(self.first)
        self.paths.clear()
        self.reported = {"lastCommand": mixed}
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_software(self.first, smart_maps=iter(maps))
            ) as supplied,
        ):
            first = present((await anext(supplied)).last_command)
            self.assertEqual(present(first.targets)[1].name, "Kitchen")
            zone = {**tagged, "regions": [{"type": "zid", "region_id": "3"}]}
            await self.publish_shadow_update(
                {"reported": {"lastCommand": zone}}, 2
            )
            second = present((await anext(supplied)).last_command)
            (target,) = present(second.targets)
            self.assertEqual(target.name, "Table")
            self.assertEqual(second.tag_ids, frozenset())
        self.assertEqual(self.paths, [])

    async def test_last_command_names_from_a_watched_software_report(
        self,
    ) -> None:
        # Soho lastCommand with a constructed pair of same-ID targets.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "j710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1, "maps": 3},
                }
            },
        }
        (robot,) = await self.client.robots(refresh=True)
        topic = "test/iot/things/downstairs/shadow/name/rw-software"
        self.shadow_reports[topic + "/get"] = {
            "lastCommand": {
                "command": "start",
                "favorite_id": "weekend",
                "initiator": "schedule",
                "time": 1642269600,
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "regions": [
                    {"region_id": "3", "type": "rid"},
                    {"region_id": "3", "type": "zid"},
                ],
            }
        }
        self.paths.clear()
        fresh = present(
            await self.client.last_command(robot, resolve_names=True)
        )
        self.assertEqual(present(fresh.targets)[1].name, "Table")
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

        maps = await self.client.smart_maps(robot)
        self.paths.clear()
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_software(robot)) as updates,
        ):
            report = await anext(updates)
            original = present(report.last_command)
            named = present(
                await self.client.last_command(
                    robot, software=report, smart_maps=iter(maps)
                )
            )
            self.assertEqual(named.favorite_id, "weekend")
            self.assertEqual(
                [area.name for area in present(named.targets)],
                ["Kitchen", "Table"],
            )
            self.assertIsNone(present(original.targets)[0].name)
            self.assertEqual(self.paths, [])
            automatic = await self.client.last_command(
                robot, software=report, resolve_names=True
            )
            self.assertEqual(
                present(present(automatic).targets)[0].name, "Kitchen"
            )
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            self.paths.clear()
            await self.publish_shadow_update(
                {"reported": {"lastCommand": {"command": "dock"}}},
                2,
                base=topic,
            )
            dock = await anext(updates)
            self.assertEqual(present(dock.last_command).name, "dock")
            self.assertIs(
                await self.client.last_command(
                    robot, software=dock, resolve_names=True
                ),
                dock.last_command,
            )
        self.assertEqual(self.paths, [])
        self.assertEqual(self.shadow_reads, [topic + "/get"] * 2)

    async def test_scheduled_favorite_keeps_link_and_separate_start_times(
        self,
    ) -> None:
        # Lewis simulator mission 138 with a constructed Soho favorite link.
        self.reported = {
            "cleanSchedule2": [
                {
                    "enabled": False,
                    "type": 0,
                    "start": {"day": [0, 6], "hour": 18, "min": 0},
                    "cmdStr": (
                        "{'command':'start','favorite_id':'weekend',"
                        "'pmap_id':'floor','user_pmapv_id':'revision',"
                        "'ordered':1,'regions':[{'region_id':'2','type':'rid'},"
                        "{'region_id':'8','type':'rid'},"
                        "{'region_id':'9','type':'rid'}]}"
                    ),
                }
            ]
        }
        start: CommandPayload = {
            "command": "start",
            "favorite_id": "weekend",
            "initiator": "schedule",
            "time": 1642269600,
            "pmap_id": "floor",
            "user_pmapv_id": "revision",
            "ordered": 1,
            "regions": [
                {"region_id": "2", "type": "rid"},
                {"region_id": "8", "type": "rid"},
                {"region_id": "9", "type": "rid"},
            ],
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION,
                "nMssn": 138,
                "softwareVer": "soho+22.29.10+fixture",
                "timestamp": 1642274272,
                "startTime": 1642269627,
                "durationM": 75,
                "runM": 4,
                "cmd": start,
            }
        ]
        async with asyncio.timeout(8):
            schedule = await self.client.schedule(self.first)
            self.reported = {"lastCommand": start}
            last = present(await self.client.last_command(self.first))
            (mission,) = await self.client.mission_history(self.first)
        (entry,) = present(schedule.entries)
        self.assertEqual(entry.local_time, time(18))
        self.assertIsNone(entry.command.timestamp)
        self.assertIsNone(entry.command.initiator)
        for command in (entry.command, last, present(mission.command)):
            self.assertEqual(command.favorite_id, "weekend")
            self.assertEqual(
                [area.area_id for area in present(command.targets)],
                ["2", "8", "9"],
            )
        self.assertEqual(last.initiator, "schedule")
        self.assertEqual(last.timestamp, datetime(2022, 1, 15, 18, tzinfo=UTC))
        self.assertEqual(mission.command, last)
        self.assertEqual(
            mission.started_at, datetime(2022, 1, 15, 18, 0, 27, tzinfo=UTC)
        )

    async def test_ruby_software_refresh_replaces_favorite_with_empty_command(
        self,
    ) -> None:
        # Construct a gap between a Lewis favorite and Ruby's simulator snapshot.
        self.reported = {"lastCommand": LEWIS_FAVORITE_START}
        self.paths.clear()
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_software(self.first)) as updates,
        ):
            initial = await anext(updates)
            self.version = 4
            self.reported = {
                "softwareVer": "ruby+1.2.12+Firmware-Production+57",
                "lastSwUpdate": "2022-01-14 16:56:57+0000",
                "lastCommand": {},
            }
            await self.publish_shadow_update({"reported": {"batPct": 76}}, 3)
            refreshed = await anext(updates)
            self.assertEqual(refreshed.shadow_version, 4)
            self.assertEqual(
                refreshed.last_updated_at,
                datetime(2022, 1, 14, 16, 56, 57, tzinfo=UTC),
            )
            self.assertIsNone(
                await self.client.last_command(
                    self.first, software=refreshed, resolve_names=True
                )
            )
            self.assertEqual(
                present(initial.last_command).favorite_id, "morning"
            )
        self.assertEqual(self.paths, [])
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/downstairs/shadow/get"] * 2
        )

    async def test_filtered_timeline_keeps_the_recorded_favorite(self) -> None:
        # Apply Ruby's separate event filters to Lewis simulator mission 142.
        self.timeline = {
            "ver": "2.5.0",
            "nMssn": 142,
            "cmd": LEWIS_FAVORITE_START,
            "event": [],
            "finEvents": [{"ts": 1642498287, "type": "start"}],
        }
        self.paths.clear()
        job = await self.client.current_job(self.first, timeout=5)
        timeline = present(job.timeline)
        self.assertEqual(timeline.current_events, ())
        self.assertIsNone(timeline.future_events)
        self.assertEqual(timeline.visits, ())
        self.assertEqual(timeline.net_visit_time, timedelta())
        self.assertEqual(present(job.command).favorite_id, "morning")
        self.assertIsNone(job.estimated_minutes_remaining)

        self.response_overrides["/v1/downstairs/pmaps"] = [
            {
                "pmap_id": "floor",
                "active_pmapv_id": "active",
                "user_pmapv_id": "revision",
                "active_pmapv_details": {
                    "regions": [
                        {"id": "2", "name": "Kitchen"},
                        {"id": "9", "name": "Living Room"},
                    ]
                },
            }
        ]
        self.timeline["finEvents"] = [
            {
                "type": "room",
                "ts": 1642498336,
                "ets": 1642499141,
                "room": {
                    "pmapId": "floor",
                    "pmapvId": "active",
                    "rid": "2",
                    "passCount": 1,
                    "status": 0,
                },
            },
            {"ts": 1642498287, "type": "start"},
        ]
        progressed = await self.client.current_job(
            self.first, timeout=5, state=job.state, resolve_names=True
        )
        self.assertIsNone(progressed.active_target)
        (remaining,) = present(progressed.remaining_targets)
        self.assertEqual(remaining.name, "Living Room")
        self.assertIsNone(progressed.estimated_minutes_remaining)
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
        self.paths.clear()

        del self.timeline["finEvents"]
        self.timeline["event"] = [{"ts": 1642500058, "type": "fin"}]
        finished = await self.client.current_job(self.first, timeout=5)
        recorded = present(finished.timeline)
        self.assertIsNone(recorded.visits)
        self.assertIsNone(recorded.net_visit_time)
        self.assertIsNone(finished.command)
        self.assertEqual(present(recorded.command).favorite_id, "morning")
        self.assertEqual(self.paths, [])

    async def test_favorite_link_in_history_timeline_and_last_command(
        self,
    ) -> None:
        # Lewis simulator missions 142 and 144, with Ruby's last-command copy.
        start = LEWIS_FAVORITE_START
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                "nMssn": 142,
                "missionId": "morning-run",
                "timestamp": 1642500130,
                "startTime": 1642498287,
                "dockedAtStart": True,
                "done": "ok",
                "done_raw": "ok",
                "durationM": 29,
                "doneM": 0,
                "flags": 32,
                "initiator": "localApp",
                "pauseId": 0,
                "runM": 29,
                "softwareVer": "lewis+3.20.7+fixture",
                "cmd": start,
            }
        ]
        self.timeline = {
            "ver": "2.5.0",
            "nMssn": 142,
            "mission_id": "morning-run",
            "event": [{"ts": 1642500058, "type": "fin"}],
            "cmd": start,
        }
        self.reported = {
            "softwareVer": "lewis+3.20.7+fixture",
            "lastCommand": start,
        }
        async with asyncio.timeout(8):
            (mission,) = await self.client.mission_history(self.first)
            job = await self.client.current_job(self.first, timeout=5)
            last = await self.client.last_command(self.first)
        timeline = present(job.timeline)
        self.assertIsNone(job.command)
        self.assertIsNone(job.options)
        self.assertIsNone(job.estimated_minutes_remaining)
        self.assertEqual(mission.mission_id, "morning-run")
        self.assertEqual(timeline.mission_id, "morning-run")
        self.assertIn("morning-run", repr(timeline))
        for command in (mission.command, timeline.command, last):
            recorded = present(command)
            self.assertEqual(recorded.favorite_id, "morning")
            self.assertIs(recorded.ordered, True)
            self.assertEqual(
                [area.area_id for area in present(recorded.targets)],
                ["2", "9"],
            )

        # Sapphire's MissionTimelineManager emits only these command fields.
        self.timeline["cmd"] = {
            "command": "start",
            "initiator": "localApp",
            "time": 1642498286,
        }
        self.paths.clear()
        compact = await self.client.mission_timeline(
            self.first, timeout=5, resolve_names=True, include_estimate=True
        )
        self.assertEqual(self.paths, [])
        self.assertEqual(compact.mission_id, "morning-run")
        summary = present(compact.command)
        self.assertEqual(summary.name, "start")
        self.assertEqual(summary.initiator, "local_app")
        self.assertEqual(
            summary.timestamp, datetime.fromtimestamp(1642498286, UTC)
        )
        self.assertIsNone(summary.favorite_id)
        self.assertIsNone(summary.targets)
        archived = present(compact.match_history([mission]).mission)
        self.assertIs(archived, mission)
        self.assertEqual(present(archived.command).favorite_id, "morning")

        manual = {
            "command": "clean",
            "initiator": "manual",
            "time": 1643279809,
        }
        # Daredevil explicitly clears fields left over from the prior command.
        cleared = {
            **manual,
            "favorite_id": None,
            "ordered": None,
            "pmap_id": None,
            "regions": None,
            "robot_id": None,
            "select_all": None,
            "user_pmapv_id": None,
        }
        for replacement in (manual, cleared):
            async with (
                asyncio.timeout(8),
                aclosing(self.client.watch_software(self.first)) as updates,
            ):
                initial = await anext(updates)
                self.assertEqual(
                    present(initial.last_command).favorite_id, "morning"
                )
                await self.publish_shadow_update(
                    {"reported": {"lastCommand": replacement}}, 2
                )
                updated = await anext(updates)
                self.assertEqual(updated.version, "lewis+3.20.7+fixture")
                cleaning = present(updated.last_command)
                self.assertEqual(cleaning.name, "clean")
                self.assertEqual(cleaning.initiator, "manual")
                self.assertEqual(
                    cleaning.timestamp, datetime.fromtimestamp(1643279809, UTC)
                )
                self.assertIsNone(cleaning.favorite_id)
                self.assertIsNone(cleaning.targets)
                self.assertIsNone(cleaning.map_id)
                self.assertIsNone(cleaning.select_all)
        self.assertTrue(self.messages.empty())

    async def test_discovery_room_on_live_and_archived_timelines(self) -> None:
        # Lewis simulator 119, then the Lewis and San Marino completion writers.
        event = {"type": "disc", "ts": 1620982306, "ets": 1620982369}
        explore = {"type": "explore", "ts": 1620985352, "ets": 1620985352}
        self.timeline = {
            "ver": "2.2.0",
            "nMssn": 119,
            "finEvents": [explore, event],
        }
        self.paths.clear()
        report = await self.client.mission_timeline(
            self.first, timeout=5, resolve_names=True
        )
        interval, exploration = present(report.intervals)
        self.assertIs(exploration.kind, IntervalKind.EXPLORATION)
        self.assertEqual(exploration.elapsed, timedelta())
        self.assertIs(interval.kind, IntervalKind.DISCOVERY)
        self.assertEqual(interval.elapsed, timedelta(seconds=63))
        self.assertIsNone(interval.discovered_room)
        self.assertEqual(self.paths, [])

        version = {"pmapId": "floor", "pmapvId": "revision"}
        self.timeline["finEvents"] = [
            {**event, "disc": {**version, "rid": "3"}}
        ]
        mapped = await self.client.mission_timeline(
            self.first, timeout=5, resolve_names=True
        )
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
        legacy = {**event, "disc": {**version, "regionId": 3}}
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {**MISSION, "nMssn": 119, "timeline": {"finEvents": [legacy]}}
        ]
        (mission,) = await self.client.mission_history(self.first)
        detail = await self.client.mission_detail(
            self.first, mission, resolve_names=True
        )
        for run in (mapped, detail):
            (interval,) = present(run.intervals)
            room = present(interval.discovered_room)
            self.assertEqual(room.version, MapVersion("floor", "revision"))
            self.assertEqual(room.room_id, "3")
            self.assertEqual(room.name, "Kitchen")
            self.assertEqual(run.visits, ())
            self.assertEqual(run.localization_time, timedelta())
            self.assertEqual(
                run.interval_time(IntervalKind.DISCOVERY),
                timedelta(seconds=63),
            )

    async def test_timeline_skips_unversioned_plans_and_unmapped_locations(
        self,
    ) -> None:
        # Ruby can report a plan before SLAM supplies a map revision.
        plan = {
            "pmapId": "floor",
            "type": "drc",
            "ordered": 1,
            "upcoming": [{"type": "rid", "rid": "3"}],
        }
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 8,
            "event": [{"type": "plan", "ts": 10, "plan": plan}],
        }
        self.paths.clear()
        async with asyncio.timeout(8):
            initial = await self.client.mission_timeline(
                self.first, timeout=5, resolve_names=True
            )
            self.assertIsNone(initial.area_plan)
            self.assertEqual(self.paths, [])

            version = {"pmapId": "floor", "pmapvId": "revision"}
            self.timeline["event"] = [
                {
                    "type": "plan",
                    "ts": 11,
                    "plan": {
                        **plan,
                        **version,
                        "upcoming": [{"type": "poly", "polyid": "3"}],
                    },
                },
                {
                    "type": "poly",
                    "ts": 12,
                    "poly": {**version, "rid": "-1", "polyid": "3"},
                },
                {
                    "type": "travel",
                    "ts": 13,
                    "travel": {"dest": "dock", "reason": 1},
                },
            ]
            moving = await self.client.mission_timeline(
                self.first, timeout=5, resolve_names=True
            )
            self.assertIsNone(moving.area_plan)
            _, polygon, travel = present(moving.current_events)
            self.assertEqual(
                polygon.target,
                PolygonTarget(
                    MapVersion("floor", "revision"), "3", None, None, None
                ),
            )
            self.assertEqual(present(travel.travel).reason_code, 1)
            self.assertEqual(self.paths, [])

            self.timeline["event"] = [
                {"type": "plan", "ts": 14, "plan": {**plan, **version}}
            ]
            mapped = await self.client.mission_timeline(
                self.first, timeout=5, resolve_names=True
            )
        self.assertEqual(present(mapped.area_plan).areas[0].name, "Kitchen")
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

    async def test_mixed_plan_matches_command_before_loading_estimates(
        self,
    ) -> None:
        # Construct Ruby's completed plan event while traveling to a room.
        version = {"pmapId": "floor", "pmapvId": "revision"}
        room = {"type": "rid", "rid": "3"}
        zone = {"type": "zid", "zid": "3"}
        targets = [room, zone]
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 8,
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "ordered": 1,
                "regions": [{"type": "rid", "region_id": "3"}],
            },
            "event": [
                {
                    "type": "travel",
                    "ts": 12,
                    "travel": {**version, "dest": "room", "rid": "3"},
                }
            ],
            "finEvents": [
                {
                    "type": "plan",
                    "ts": 11,
                    "plan": {
                        **version,
                        "type": "drc",
                        "ordered": 1,
                        "upcoming": targets,
                    },
                }
            ],
        }
        path = "/v1/robots/downstairs/time-estimates"
        row = {
            "unit": "minute",
            "estimate": 21,
            "confidence": "GOOD_CONFIDENCE",
        }
        self.response_overrides[path] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [{"region_id": "3", "time_estimates": [row]}],
                }
            ],
        }
        maps = await self.client.smart_maps(self.first)
        self.paths.clear()
        mixed = await self.client.current_job(
            self.first, timeout=5, smart_maps=maps
        )
        self.assertEqual(
            [area.name for area in present(mixed.remaining_targets)],
            ["Kitchen", "Table"],
        )
        self.assertIsNone(mixed.estimated_minutes_remaining)
        self.assertEqual(self.paths, [])

        targets.clear()
        projected = await self.client.current_job(
            self.first, timeout=5, smart_maps=maps
        )
        plan = present(present(projected.timeline).area_plan)
        self.assertEqual(plan.source, "command")
        self.assertEqual(plan.areas[0].name, "Kitchen")
        self.assertEqual(projected.estimated_minutes_remaining, 21)
        self.assertEqual(self.paths, [path])

    async def test_timeline_commands_only_request_maps_for_scoped_areas(
        self,
    ) -> None:
        # San Marino command shape and a constructed skip on the same floor.
        command: CommandPayload = {
            "command": "start",
            "initiator": "localApp",
            "time": 1568810740,
            "ordered": 0,
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "regions": [{"region_id": "3"}],
        }
        skip: CommandPayload = {
            "command": "skip",
            "robot_id": "upstairs",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"type": "rid", "region_id": "3"}],
        }
        self.timeline = {
            "ver": "2.5.0",
            "nMssn": 36,
            "cmd": command,
            "event": [{"type": "pause", "ts": 1568810760}],
            "finEvents": [{"type": "cmd", "ts": 1568810750, "cmd": skip}],
        }
        self.paths.clear()
        async with asyncio.timeout(8):
            report = await self.client.mission_timeline(
                self.first,
                timeout=5,
                resolve_names=True,
                include_estimate=True,
            )
            (target,) = present(present(report.command).targets)
            self.assertEqual(target.area_id, "3")
            self.assertIsNone(target.kind)
            self.assertIsNone(report.area_plan)
            (foreign,) = present(report.command_events)
            self.assertIsNone(present(foreign.command.targets)[0].name)
            self.assertEqual(self.paths, [])

            self.timeline["cmd"] = {
                **LEWIS_FAVORITE_START,
                "robot_id": "upstairs",
            }
            unrelated = await self.client.mission_timeline(
                self.first,
                timeout=5,
                resolve_names=True,
                include_estimate=True,
            )
            self.assertEqual(present(unrelated.command).favorite_id, "morning")
            self.assertIsNone(unrelated.area_plan)
            self.assertIsNone(unrelated.estimated_minutes_remaining)
            self.assertEqual(self.paths, [])

            self.timeline["cmd"] = command
            skip["robot_id"] = "downstairs"
            scoped = await self.client.mission_timeline(
                self.first, timeout=5, resolve_names=True
            )
            (local,) = present(scoped.command_events)
            self.assertEqual(present(local.command.targets)[0].name, "Kitchen")
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

            command["regions"] = [{"type": "zid", "region_id": "3"}]
            self.timeline["finEvents"] = []
            planned = await self.client.mission_timeline(
                self.first, timeout=5, resolve_names=True
            )
        plan = present(planned.area_plan)
        self.assertEqual(plan.user_map_version_id, "edited")
        self.assertEqual(plan.areas[0].name, "Table")
        self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 2)

    async def test_timeline_resolves_current_and_upcoming_areas(self) -> None:
        version = {"pmapId": "floor", "pmapvId": "revision"}
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 8,
            "event": [
                {"type": "room", "ts": 1, "room": {**version, "rid": "3"}},
                {
                    "type": "plan",
                    "plan": {
                        **version,
                        "type": "clean",
                        "ordered": 1,
                        "upcoming": [
                            {"type": "rid", "rid": "3"},
                            {"type": "zid", "zid": "3"},
                        ],
                    },
                },
            ],
        }
        async with asyncio.timeout(8):
            maps = await self.client.smart_maps(self.first)
            unnamed, report = await asyncio.gather(
                self.client.mission_timeline(
                    self.first, timeout=5, resolve_names=True, smart_maps=[]
                ),
                self.client.mission_timeline(
                    self.first, timeout=5, smart_maps=maps
                ),
            )
            self.assertEqual(
                self.timeline_requests,
                ["test/robots/things/downstairs/mission/timeline/request"],
            )
            self.assertIsNone(present(unnamed.current_events)[0].name)
            self.assertEqual(present(report.current_events)[0].name, "Kitchen")
            self.assertEqual(
                [a.name for a in present(report.area_plan).areas], ["Table"]
            )
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 1)
            output = io.StringIO()
            with redirect_stdout(output):
                await _show(self.client, "timeline")
            self.assertIn("Kitchen", output.getvalue())
            self.assertIn("Table", output.getvalue())
            self.assertIn("Timeline support unknown", output.getvalue())
            self.assertTrue(self.messages.empty())

    async def test_remaining_time_uses_active_cleaning_and_upcoming_zone(self):
        path = "/v1/robots/downstairs/time-estimates"
        room = {
            "type": "room",
            "ts": 100,
            "room": {
                "pmapId": "floor",
                "pmapvId": "revision",
                "rid": "3",
            },
        }
        first_room: CommandRegion = {
            "region_id": "3",
            "type": "rid",
            "params": {"twoPass": True},
        }
        command: CommandPayload = {
            "command": "start",
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "regions": [first_room, {"region_id": "3", "type": "zid"}],
        }
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 8,
            "cmd": command,
            "event": [room, {"type": "pause", "ts": 280}],
            "finEvents": [{"type": "charge", "ts": 120, "ets": 180}],
        }
        estimate = {
            "unit": "minute",
            "estimate": 5,
            "confidence": "GOOD_CONFIDENCE",
        }
        self.responses[path] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                estimate,
                                {
                                    **estimate,
                                    "estimate": 14,
                                    "params": {"twoPass": True},
                                },
                            ],
                        }
                    ],
                    "zones": [{"zone_id": "3", "time_estimates": [estimate]}],
                }
            ],
        }
        async with asyncio.timeout(8):
            plain = await self.client.mission_timeline(self.first, timeout=5)
            self.assertIsNone(plain.estimated_minutes_remaining)
            self.assertNotIn(path, self.paths)
            report = await self.client.mission_timeline(
                self.first,
                timeout=5,
                resolve_names=True,
                include_estimate=True,
            )
            # The pause freezes the clock after two minutes of cleaning.
            self.assertEqual(report.estimated_minutes_remaining, 17)
            self.assertEqual(self.paths.count(path), 1)
            self.assertEqual(present(report.area_plan).areas[0].name, "Table")
            estimates = cast("TimeEstimateReport", self.responses[path])
            assert "pmaps" in estimates
            floor = estimates["pmaps"][0]
            assert "zones" in floor
            floor["zones"].clear()
            incomplete = await self.client.mission_timeline(
                self.first, timeout=5, include_estimate=True
            )
            self.assertIsNone(incomplete.estimated_minutes_remaining)
            self.assertIsNone(incomplete.time_estimate)
            self.assertEqual(incomplete.number, 8)

            # The next room repeats the active room with different options.
            command["regions"] = [
                first_room,
                {"region_id": "3", "type": "rid"},
            ]
            repeated = await self.client.mission_timeline(
                self.first, timeout=5, include_estimate=True
            )
            (upcoming,) = present(repeated.area_plan).areas
            self.assertIs(upcoming.kind, AreaType.ROOM)
            self.assertEqual(upcoming.area_id, "3")
            self.assertEqual(repeated.estimated_minutes_remaining, 14)

    async def test_dock_return_time_restarts_after_charging(self) -> None:
        # Reconstruct Ruby 103 just before each arrival at the dock.
        recovery = {
            "type": "travel",
            "ts": 1643290924,
            "travel": {"dest": "dock", "reason": 7},
        }
        self.timeline = {"ver": "2.5.0", "nMssn": 103, "event": [recovery]}
        self.paths.clear()
        job = await self.client.current_job(self.first, timeout=5)
        reason = present(job.dock_return_reason)
        self.assertIs(reason, DockReturnReason.ERROR_MAY_RESUME)
        self.assertFalse(reason.ends_mission)
        timeline = present(job.timeline)
        self.assertEqual(
            timeline.docking_minutes(
                at=datetime.fromtimestamp(1643291300, UTC)
            ),
            6,
        )
        self.assertIsNone(job.estimated_minutes_remaining)

        self.timeline["finEvents"] = [
            {"type": "charge", "ts": 1643291301, "ets": 1643291312},
            {**recovery, "ets": 1643291301},
        ]
        self.timeline["event"] = [
            {
                "type": "travel",
                "ts": 1643292016,
                "travel": {"dest": "dock", "reason": 1},
            }
        ]
        final = await self.client.current_job(self.first, timeout=5)
        reason = present(final.dock_return_reason)
        self.assertIs(reason, DockReturnReason.END_MISSION)
        self.assertTrue(reason.ends_mission)
        timeline = present(final.timeline)
        for timestamp, minutes in ((1643292075, 0), (1643292076, 1)):
            self.assertEqual(
                timeline.docking_minutes(
                    at=datetime.fromtimestamp(timestamp, UTC)
                ),
                minutes,
            )
        self.assertIsNone(final.estimated_minutes_remaining)
        self.assertEqual(self.paths, [])

    async def test_remaining_time_between_rooms_and_on_final_dock_return(
        self,
    ) -> None:
        # Lewis 143 during its two trips, with constructed room estimates.
        version = {"pmapId": "floor", "pmapvId": "revision"}
        first = {
            "type": "room",
            "ts": 1642671643,
            "ets": 1642673031,
            "room": {**version, "rid": "2", "status": 0},
        }
        travel = {
            "type": "travel",
            "ts": 1642673031,
            "travel": {**version, "dest": "room", "rid": "8"},
        }
        self.timeline = {
            "ver": "2.5.0",
            "nMssn": 143,
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "ordered": 1,
                "regions": [
                    {"type": "rid", "region_id": "2"},
                    {"type": "rid", "region_id": "8"},
                ],
            },
            "event": [travel],
            "finEvents": [first],
        }
        path = "/v1/robots/downstairs/time-estimates"
        row = {"unit": "minute", "confidence": "GOOD_CONFIDENCE"}
        self.response_overrides[path] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": room,
                            "time_estimates": [{**row, "estimate": minutes}],
                        }
                        for room, minutes in (("2", 21), ("8", 9))
                    ],
                }
            ],
        }
        self.paths.clear()
        moving = await self.client.current_job(self.first, timeout=5)
        self.assertEqual(present(moving.active_target).area_id, "8")
        (upcoming,) = present(moving.remaining_targets)
        self.assertEqual(upcoming.area_id, "8")
        self.assertEqual(moving.estimated_minutes_remaining, 9)
        self.assertIsNone(present(moving.time_estimate).active_area_minutes)
        self.assertEqual(self.paths, [path])

        self.timeline["event"] = [
            {
                "type": "travel",
                "ts": 1642673534,
                "travel": {"dest": "dock", "reason": 1},
            }
        ]
        self.timeline["finEvents"] = [
            {
                "type": "room",
                "ts": 1642673043,
                "ets": 1642673534,
                "room": {**version, "rid": "8", "status": 0},
            },
            {**travel, "ets": 1642673043},
            first,
        ]
        returning = await self.client.current_job(self.first, timeout=5)
        self.assertIsNotNone(present(returning.timeline).active_dock_return)
        self.assertIsNone(returning.active_target)
        self.assertIsNone(returning.remaining_targets)
        self.assertIsNone(returning.estimated_minutes_remaining)
        self.assertEqual(self.paths, [path])

    async def test_finished_timeline_skips_estimates_even_with_targets(self):
        self.timeline["cmd"] = {
            "command": "start",
            "pmap_id": "floor",
            "regions": [{"type": "rid", "region_id": "3"}],
        }
        async with asyncio.timeout(8):
            report = await self.client.mission_timeline(
                self.first, timeout=5, include_estimate=True
            )
        self.assertIsNone(report.estimated_minutes_remaining)
        self.assertFalse(
            any(path.endswith("/time-estimates") for path in self.paths)
        )

    async def test_timeline_keeps_zero_and_marks_updating(self) -> None:
        pause = {"type": "pause", "ts": 400}
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 9,
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "regions": [{"region_id": "3", "type": "rid"}],
            },
            "event": [
                {
                    "type": "room",
                    "ts": 100,
                    "room": {
                        "pmapId": "floor",
                        "pmapvId": "revision",
                        "rid": "3",
                    },
                },
                pause,
            ],
        }
        self.response_overrides["/v1/robots/downstairs/time-estimates"] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                {
                                    "estimate": 5,
                                    "unit": "minute",
                                    "confidence": "GOOD_CONFIDENCE",
                                }
                            ],
                        },
                    ],
                }
            ],
        }
        output = io.StringIO()
        async with asyncio.timeout(8):
            job = await self.client.current_job(self.first, timeout=5)
            self.assertEqual(job.estimated_minutes_remaining, 0)
            estimate = present(job.time_estimate)
            self.assertEqual(estimate.active_area_minutes, 0)
            self.assertTrue(estimate.updating)
            pause["ts"] = 460
            overrun = await self.client.current_job(self.first, timeout=5)
            self.assertIsNone(overrun.estimated_minutes_remaining)
            self.assertTrue(present(overrun.time_estimate).updating)
            pause["ts"] = 400
            with redirect_stdout(output):
                await _show(self.client, "timeline")

        self.assertIn("Estimated cleaning left  updating", output.getvalue())
        self.assertIn("Kitchen", output.getvalue())

    async def test_favorite_estimates_share_reads_and_skip_team_totals(self):
        room = {
            "command": "start",
            "robot_id": "downstairs",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"region_id": "3", "type": "rid"}],
        }
        whole = {
            "command": "start",
            "robot_id": "downstairs",
            "select_all": True,
        }
        self.responses["/v1/user/favorites"] = [
            {
                "favorite_id": "pair",
                "name": "Pair",
                "commanddefs": [room, {**whole, "robot_id": "upstairs"}],
            },
            {"favorite_id": "room", "name": "Room", "commanddefs": [room]},
            {"favorite_id": "all", "name": "All", "commanddefs": [whole]},
        ]
        base = {
            "unit": "minute",
            "estimate": 12,
            "confidence": "GOOD_CONFIDENCE",
        }
        path = "/v1/robots/downstairs/time-estimates"
        self.responses[path] = {
            "robot_id": "downstairs",
            "time_estimates": [{**base, "estimate": 35}],
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [{"region_id": "3", "time_estimates": [base]}],
                }
            ],
        }
        output = io.StringIO()
        with redirect_stdout(output):
            await _show(
                self.client, "favorites", show_estimates=True, show_areas=True
            )
        self.assertIn("Room  12 min", output.getvalue())
        self.assertIn("All  35 min", output.getvalue())
        self.assertIn("Pair  unknown", output.getvalue())
        self.assertIn("Kitchen", output.getvalue())
        self.assertEqual(self.paths.count(path), 1)
        self.assertNotIn("/v1/robots/upstairs/time-estimates", self.paths)
        self.assertEqual(self.connections, [])

    async def test_schedule_estimates_match_each_robot_without_writes(self):
        self.reported = {
            "cleanSchedule2": [
                {
                    "start": {"day": [1], "hour": 10, "min": 0},
                    "cmd": {"command": "start"},
                    "type": 0,
                    "enabled": True,
                },
                {
                    "start": {"day": [2], "hour": 9, "min": 30},
                    "cmd": {"command": "start"},
                    "type": 0,
                    "enabled": False,
                },
            ]
        }
        for unit, minutes in (("downstairs", 40), ("upstairs", 55)):
            self.responses[f"/v1/robots/{unit}/time-estimates"] = {
                "robot_id": unit,
                "time_estimates": [
                    {
                        "unit": "minute",
                        "estimate": minutes,
                        "confidence": "GOOD_CONFIDENCE",
                    }
                ],
            }
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                await _show(self.client, "schedule", show_estimates=True)
        for unit, minutes in (("downstairs", 40), ("upstairs", 55)):
            self.assertEqual(output.getvalue().count(f"{minutes} min"), 2)
            self.assertEqual(
                self.paths.count(f"/v1/robots/{unit}/time-estimates"), 1
            )
        self.assertTrue(self.messages.empty())

    async def test_finished_timeline_does_not_claim_an_active_plan(self):
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                await _show(self.client, "timeline")
        self.assertIn("Mission 7", output.getvalue())
        self.assertIn("Finished", output.getvalue())
        self.assertIn("No remaining area plan reported", output.getvalue())

    async def test_recharge_overlaps_full_bin_until_the_run_ends(self) -> None:
        # Reconstruct Lewis 115 while charging, then use its finished events.
        full = {"type": "binFull", "ts": 1619169820}
        charge = {"type": "charge", "ts": 1619170235}
        self.timeline = {
            "ver": "2.2.0",
            "nMssn": 115,
            "event": [charge, full],
        }
        job = await self.client.current_job(self.first, timeout=5)
        interruption = present(job.interruption)
        self.assertIs(interruption.kind, IntervalKind.CHARGING)
        self.assertEqual(
            interruption.started_at, datetime.fromtimestamp(1619170235, UTC)
        )
        live = present(job.timeline)
        self.assertIsNone(live.bin_full_time)
        self.assertIsNone(live.tank_empty_time)
        self.timeline["event"] = [{"type": "fin", "ts": 1619213452}]
        self.timeline["finEvents"] = [
            {**full, "ets": 1619213452},
            {**charge, "ets": 1619213452},
        ]
        finished = await self.client.mission_timeline(self.first, timeout=5)
        self.assertIsNone(finished.current_interruption)
        self.assertEqual(finished.bin_full_time, timedelta(seconds=43632))
        self.assertEqual(finished.tank_empty_time, timedelta())

    async def test_keep_out_requests_remain_scoped_to_each_area(self) -> None:
        # Simulator mission 108 with Ruby mission and area flags.
        command: CommandPayload = {
            "command": "start",
            "initiator": "localApp",
            "time": 1643362179,
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "params": {"noKOZ": 0},
            "regions": [
                {"region_id": "10", "type": "rid", "params": {"noKOZ": 1}},
                {"region_id": "2", "type": "rid", "params": {"noKOZ": 0}},
                {"region_id": "5", "type": "rid", "params": {"twoPass": True}},
            ],
        }
        self.reported = {"lastCommand": command}
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {**MISSION_108, "cmd": command}
        ]
        (mission,) = await self.client.mission_history(self.first)
        last = await self.client.last_command(self.first)
        for recorded in (present(mission.command), present(last)):
            self.assertIs(
                present(recorded.parameters).ignore_keep_out_zones, False
            )
            first, second, third = present(recorded.targets)
            self.assertIs(
                present(first.parameters).ignore_keep_out_zones, True
            )
            self.assertIs(
                present(second.parameters).ignore_keep_out_zones, False
            )
            self.assertIsNone(present(third.parameters).ignore_keep_out_zones)

    async def test_pad_detection_and_tank_counts_are_independent(self) -> None:
        # Topaz simulator readings with a constructed pad sensor transition.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "x010020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1, "oMode": 334},
                }
            },
        }
        (robot,) = await self.client.robots(refresh=True)
        self.reported = {
            "detectedPad": "reusableWet",
            "tankPresent": True,
            "tankLvl": 80,
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION_108,
                "softwareVer": "topaz+fixture",
                "detectedPad": "undetermined",
                "numTanks": 0,
            }
        ]
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(robot)) as updates,
        ):
            initial = await anext(updates)
            self.assertIs(initial.detected_pad, PadCategory.REUSABLE_WET)
            (mission,) = await self.client.mission_history(robot)
            self.assertIs(mission.detected_pad, PadCategory.UNDETERMINED)
            self.assertEqual(mission.tanks_used, 0)
            await self.publish_shadow_update(
                {"reported": {"detectedPad": "undetermined"}},
                2,
                base="test/iot/things/downstairs/shadow/name/ro-currentstate",
            )
            updated = await anext(updates)
            self.assertIs(updated.detected_pad, PadCategory.UNDETERMINED)
            self.assertIs(updated.tank_present, True)
            self.assertEqual(updated.tank_level, 80)

    async def test_mission_and_room_mopping_options(self) -> None:
        # Topaz simulator mission 108 with constructed Sapphire options.
        command: CommandPayload = {
            "command": "start",
            "initiator": "localApp",
            "time": 1643362179,
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "ordered": 1,
            "params": {
                "padWashArea": 100,
                "padWashAfter": 0,
                "padDirtyPause": 1,
                "swScrub": 1,
            },
            "regions": [
                {
                    "region_id": "10",
                    "type": "rid",
                    "params": {
                        "padWashAfter": 1,
                        "rankOverlap": 67,
                        "swScrub": 0,
                    },
                },
                {
                    "region_id": "2",
                    "type": "rid",
                    "params": {"padWashArea": 0, "rankOverlap": 15},
                },
                {"region_id": "5", "type": "rid"},
            ],
        }
        self.reported = {"padDirtyPause": 0, "rankOverlap": 15}
        self.timeline = {"ver": "2.5.0", "nMssn": 108, "cmd": command}
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION_108,
                "softwareVer": "topaz+fixture",
                "cmd": command,
                "rankOverlap": 15,
                "detectedPad": "reusableWet",
            }
        ]
        async with asyncio.timeout(8):
            settings = await self.client.settings(self.first)
            job = await self.client.current_job(
                self.first, timeout=5, include_estimate=False
            )
            (mission,) = await self.client.mission_history(self.first)
        self.assertIs(settings.pause_on_dirty_pad, False)
        self.assertEqual(settings.pass_overlap, 15)
        options = present(job.options)
        whole = present(options.parameters)
        self.assertEqual(whole.pad_wash_area_sqft, 100)
        self.assertIs(whole.wash_pad_after_region, False)
        self.assertIs(whole.pause_on_dirty_pad, True)
        self.assertIs(whole.scrub, True)
        self.assertIsNone(whole.pass_overlap)
        first, second, third = options.targets
        detail = present(first.parameters)
        self.assertIs(detail.wash_pad_after_region, True)
        self.assertIs(detail.scrub, False)
        self.assertIsNone(detail.pad_wash_area_sqft)
        self.assertIsNone(detail.pause_on_dirty_pad)
        self.assertIs(detail.pass_overlap, PassOverlap.DETAIL_CLEAN)
        other = present(second.parameters)
        self.assertEqual(other.pad_wash_area_sqft, 0)
        self.assertIsNone(other.wash_pad_after_region)
        self.assertIsNone(other.scrub)
        self.assertEqual(other.pass_overlap, 15)
        self.assertIsNone(third.parameters)
        archived = present(mission.command)
        self.assertEqual(present(archived.parameters).pad_wash_area_sqft, 100)
        self.assertIs(present(archived.parameters).pause_on_dirty_pad, True)
        self.assertIs(mission.detected_pad, PadCategory.REUSABLE_WET)
        self.assertIsNone(mission.tanks_used)
        self.assertIsNone(mission.pass_overlap)
        room = present(archived.targets)[0]
        self.assertIs(
            present(room.parameters).pass_overlap, PassOverlap.DETAIL_CLEAN
        )
        self.assertIs(present(room.parameters).wash_pad_after_region, True)

    async def test_bin_type_change_without_a_presence_or_fullness_change(
        self,
    ) -> None:
        # Topaz simulator snapshot and the Sapphire combo bin report.
        self.reported = {
            "bin": {"present": True, "full": False, "type": "std"},
            "dock": {"known": True, "state": 301},
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            standard = await anext(states)
            self.assertIs(standard.bin_type, BinType.STANDARD)
            combo = {"present": True, "full": False, "type": "combo"}
            await self.publish_shadow_update({"reported": {"bin": combo}}, 2)
            changed = await anext(states)
            self.assertIs(changed.bin_type, BinType.COMBO)
            self.assertIs(changed.bin_present, True)
            self.assertIs(changed.bin_full, False)
            self.assertIs(
                present(changed.dock).evacuation_mode, DockMode.READY
            )
            self.assertIs(standard.bin_type, BinType.STANDARD)
            self.assertEqual(len(self.shadow_reads), 1)

    async def test_ruby_dock_state_across_live_and_archived_reports(
        self,
    ) -> None:
        # Ruby simulator dock with the handshake state from 015671d4.
        self.reported = {
            "bin": {"present": True, "full": False},
            "dock": {"known": True, "state": 301},
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {**MISSION_108, "softwareVer": "ruby+fixture"}
        ]
        self.response_overrides["/v1/evachistory"] = {
            "EvacReports": [
                {
                    "dockId": "base",
                    "dockPn": "part",
                    "dockVer": "fixture",
                    "robotId": "downstairs",
                    "evacType": "localApp",
                    "nMssn": 108,
                    "state": 364,
                    "full": False,
                    "fullTransition": False,
                    "timestamp": 1643363280,
                }
            ]
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            initial = present((await anext(states)).dock)
            self.assertIs(initial.evacuation_mode, DockMode.READY)
            await self.publish_shadow_update(
                {"reported": {"dock": {"state": 364}}}, 2
            )
            changed = present((await anext(states)).dock)
            self.assertEqual(changed.state, 364)
            self.assertEqual(changed.error_states, (364,))
            self.assertIsNone(changed.evacuation_mode)
            self.assertIsNone(changed.error_code)

        dock = await self.client.dock_history(self.first)
        (mission,) = await self.client.mission_history(
            self.first, dock_history=dock
        )
        (event,) = present(mission.evacuation_reports)
        self.assertIs(event.initiator, MissionInitiator.LOCAL_APP)
        self.assertEqual(event.raw_initiator, "localApp")
        self.assertEqual(event.dock_state, 364)
        self.assertEqual(present(mission.fault).number, 364)
        self.assertIs(mission.outcome, MissionOutcome.COMPLETED)
        self.assertEqual(self.paths.count("/v1/evachistory"), 1)

    async def test_live_bin_sensor_controls_evacuation_despite_history_flags(
        self,
    ) -> None:
        # Soho simulator dock with a constructed edge-off report and bin changes.
        self.reported = {
            "cleanMissionStatus": {**MISSION_STATUS, "nMssn": 593},
            "bin": {"present": True, "full": True, "type": "std"},
            "dock": {"known": True, "state": 301},
            "evacAllowed": True,
            "openOnly": True,
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION_108,
                "softwareVer": "soho+22.29.10+fixture",
                "nMssn": 593,
                "flags": 0x22,
            }
        ]
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            initial = await anext(states)
            history = await self.client.mission_history(self.first)
            mission = present(initial.match_history(history).mission)
            self.assertIn(MissionFlag.BIN_REMOVED, mission.flags)
            self.assertIs(initial.bin_present, True)
            ready = await self.client.available_actions(
                self.first, state=initial
            )
            self.assertIs(present(ready.settings).edge_cleaning, False)
            self.assertTrue(ready[Action.EVACUATE].available)

            await self.publish_shadow_update(
                {"reported": {"bin": {"present": False}}}, 2
            )
            removed = await anext(states)
            blocked = await self.client.available_actions(
                self.first, state=removed, settings=ready.settings
            )
            (reason,) = blocked[Action.EVACUATE].reasons
            self.assertIs(reason.code, ReasonCode.BIN_MISSING)
            self.assertIs(reason.dock_mode, DockMode.BIN_MISSING)
            self.assertIs(reason.dock_state, DockState.READY)

            await self.publish_shadow_update(
                {"reported": {"bin": {"present": True}}}, 3
            )
            restored = await self.client.available_actions(
                self.first, state=await anext(states), settings=ready.settings
            )
            self.assertTrue(restored[Action.EVACUATE].available)
        self.assertEqual(len(self.shadow_reads), 2)
        self.assertTrue(self.messages.empty())

    async def test_full_bin_override_is_independent_of_the_saved_preference(
        self,
    ) -> None:
        # Sapphire mission 108 with explicit command overrides.
        command: CommandPayload = {
            "command": "start",
            "time": 1643364000,
            "initiator": "localApp",
            "params": {"binPause": False},
        }
        self.reported = {"binPause": True, "lastCommand": command}
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION_108,
                "cmd": {
                    **command,
                    "time": 1643362179,
                    "params": {"binPause": True},
                },
            }
        ]
        async with asyncio.timeout(8):
            settings = await self.client.settings(self.first)
            last = present(await self.client.last_command(self.first))
            (mission,) = await self.client.mission_history(self.first)
        self.assertIs(settings.pause_on_full_bin, True)
        self.assertIs(present(last.parameters).pause_on_full_bin, False)
        recorded = present(mission.command)
        self.assertIs(present(recorded.parameters).pause_on_full_bin, True)
        self.assertIn(MissionFlag.PAUSE_ON_FULL_BIN, mission.flags)
        self.assertNotIn(MissionFlag.BIN_FULL, mission.flags)
        self.assertIs(mission.outcome, MissionOutcome.COMPLETED)

    async def test_reported_edge_preference_and_last_command(self) -> None:
        # Constructed command toggle alongside the Lewis simulator setting.
        self.reported = {
            "openOnly": False,
            "lastCommand": {"command": "start", "params": {"openOnly": False}},
        }
        async with asyncio.timeout(8):
            settings = await self.client.settings(self.first)
            command = present(await self.client.last_command(self.first))
        self.assertIs(settings.edge_cleaning, True)
        self.assertIs(present(command.parameters).edge_cleaning, False)

    async def test_carpet_sensor_error_from_current_job_to_history(
        self,
    ) -> None:
        # Constructed Sapphire reports for a carpet sensor timeout.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "j755840",
                    "password": "dummy",
                    "cap": {"tLine": 2},
                }
            },
        }
        run = {"nMssn": 108, "missionId": "sensor-run"}
        self.reported = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                **run,
                "cycle": "clean",
                "phase": "stuck",
                "error": 1011,
            }
        }
        event = {
            "type": "error",
            "ts": 1699999990,
            "error": {"type": 3, "value": 1011},
        }
        self.timeline = {
            "ver": "2.12.3",
            "mission_id": "sensor-run",
            "nMssn": 108,
            "event": [event],
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION,
                **run,
                "timestamp": 1700000010,
                "done": "stuck",
                "done_raw": "stuck",
                "pauseId": 1011,
                "timeline": {"finEvents": [{**event, "ets": 1700000005}]},
            }
        ]
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            job = await self.client.current_job(robot, timeout=5)
            history = await self.client.mission_history(robot)
        archived = present(
            present(job.timeline).match_history(history).mission
        )
        (finished,) = present(archived.intervals)
        current = present(job.interruption)
        for error in (current, finished):
            self.assertIs(error.error_type, TimelineErrorType.CARPET_DETECTION)
            self.assertEqual(error.error_code, 1011)
        for report in (present(job.mission), current, finished, archived):
            self.assertIs(
                present(report.fault).reason, FaultReason.CARPET_DETECTION
            )

    async def test_current_job_combines_state_timeline_names_and_estimate(
        self,
    ) -> None:
        self.reported = {
            "batPct": 80,
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "cycle": "clean",
                "phase": "stop",
                "nMssn": 8,
                "mssnM": 12,
                "mssnStrtTm": 1699999940,
            },
        }
        self.responses["/v1/robots/downstairs/time-estimates"] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                {
                                    "unit": "minute",
                                    "estimate": 5,
                                    "confidence": "GOOD_CONFIDENCE",
                                }
                            ],
                        }
                    ],
                    "zones": [
                        {
                            "zone_id": "3",
                            "time_estimates": [
                                {
                                    "unit": "minute",
                                    "estimate": 3,
                                    "confidence": "GOOD_CONFIDENCE",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 8,
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "ordered": 1,
                "params": {
                    "operatingMode": 2,
                    "twoPass": True,
                    "noAutoPasses": False,
                    "carpetBoost": False,
                    "noKOZ": 0,
                },
                "regions": [
                    {"type": "rid", "region_id": "3"},
                    {"type": "zid", "region_id": "3"},
                ],
            },
            "event": [
                {
                    "type": "room",
                    "ts": 900,
                    "room": {
                        "pmapId": "floor",
                        "pmapvId": "revision",
                        "rid": "3",
                    },
                },
                {"type": "pause", "ts": 990},
            ],
            "finEvents": [],
        }
        async with asyncio.timeout(8):
            job = await self.client.current_job(
                self.first, timeout=5, resolve_names=True
            )
            self.assertEqual(job.state.battery_percent, 80)
            mission = present(job.mission)
            self.assertEqual(mission.phase, "stop")
            self.assertEqual(mission.elapsed_minutes, 1)
            self.assertIs(job.timeline_supported, True)
            self.assertEqual(job.elapsed_minutes, 1)
            self.assertEqual(job.estimated_minutes_remaining, 7)
            estimate = present(job.time_estimate)
            self.assertIs(estimate, present(job.timeline).time_estimate)
            self.assertEqual(estimate.active_area_minutes, 4)
            self.assertEqual(estimate.total_minutes, 7)
            self.assertFalse(estimate.updating)
            self.assertIsNone(job.recharge_ends_at)
            self.assertEqual(
                job.active_map_versions, {MapVersion("floor", "revision")}
            )
            active = present(job.active_target)
            self.assertEqual(
                (active.kind, active.name), (AreaType.ROOM, "Kitchen")
            )
            self.assertEqual(
                [area.name for area in present(job.remaining_targets)],
                ["Table"],
            )
            options = present(job.options)
            params = present(options.parameters)
            self.assertIs(params.two_pass, True)
            self.assertIs(params.carpet_boost, False)
            self.assertIs(params.ignore_keep_out_zones, False)
            interruption = present(job.interruption)
            self.assertIs(interruption.kind, IntervalKind.PAUSE)
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 1)
            self.assertEqual(
                self.paths.count("/v1/robots/downstairs/time-estimates"), 1
            )
            self.assertEqual(len(self.shadow_reads), 1)
            self.assertTrue(self.messages.empty())

            maps = await self.client.smart_maps(self.first)
            estimates = await self.client.time_estimates(self.first)
            state = await self.client.state(self.first)
            self.paths.clear()
            self.shadow_reads.clear()
            again = await self.client.current_job(
                self.first,
                timeout=5,
                state=state,
                resolve_names=True,
                smart_maps=maps,
                estimates=estimates,
            )
            self.assertEqual(again, job)
            timeline = await self.client.mission_timeline(
                self.first,
                timeout=5,
                smart_maps=iter(maps),
                estimates=iter(estimates),
            )
            self.assertEqual(timeline.estimated_minutes_remaining, 7)
            self.assertEqual(
                present(timeline.area_plan).areas[0].name, "Table"
            )
            self.assertEqual(self.paths, [])
            self.assertEqual(self.shadow_reads, [])
            self.assertTrue(self.messages.empty())

    async def test_watch_revises_recharge_and_expires_a_stopped_job(
        self,
    ) -> None:
        # Constructed Sapphire status reports on the broker's fixed clock.
        charging = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "charge",
            "mssnStrtTm": 1699999881,
            "rechrgTm": 1700000242,
            "expireTm": 0,
        }
        self.reported = {"cleanMissionStatus": charging}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            first = present((await anext(states)).mission)
            self.assertEqual(first.elapsed_minutes, 1)
            self.assertEqual(first.minutes_until_recharged, 5)
            revised = {**charging, "rechrgTm": 1700000062}
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": revised}}, 2
            )
            second = present((await anext(states)).mission)
            self.assertEqual(second.elapsed_minutes, 2)
            self.assertEqual(second.minutes_until_recharged, 1)
            stopped = {
                **charging,
                "phase": "stop",
                "rechrgTm": 0,
                "expireTm": 1700000064,
            }
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": stopped}}, 3
            )
            last = present((await anext(states)).mission)
        self.assertEqual(last.minutes_until_expiry, 2)
        self.assertIsNone(last.minutes_until_recharged)
        deadline = datetime.fromtimestamp(1700000062, UTC)
        self.assertEqual(second.recharge_ends_at, deadline)
        at_deadline = second.with_timers_at(deadline)
        self.assertEqual(at_deadline.minutes_until_recharged, 0)
        self.assertEqual(at_deadline.elapsed_minutes, 3)
        self.assertEqual(at_deadline.mission_minutes, 0)
        self.assertEqual(last.with_timers_at(deadline).minutes_until_expiry, 1)
        self.assertEqual(
            first.with_timers_at(deadline).minutes_until_recharged, 3
        )
        self.assertEqual(first.minutes_until_recharged, 5)
        self.assertEqual(len(self.shadow_reads), 1)

    async def test_watch_keeps_legacy_minutes_until_the_next_report(
        self,
    ) -> None:
        # Lewis simulator mission 234 followed by a constructed charging run.
        legacy = {
            **MISSION_STATUS,
            "cycle": "none",
            "phase": "stop",
            "initiator": "manual",
            "nMssn": 234,
            "mssnM": 17,
        }
        self.reported = {"cleanMissionStatus": legacy}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            first = present((await anext(states)).mission)
            later = datetime.fromtimestamp(1700000120, UTC)
            self.assertEqual(first.with_timers_at(later).elapsed_minutes, 17)
            charging = {
                **legacy,
                "cycle": "clean",
                "phase": "charge",
                "nMssn": 235,
                "mssnM": 18,
                "rechrgM": 7,
            }
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": charging}}, 2
            )
            second = present((await anext(states)).mission)
        self.assertEqual(second.elapsed_minutes, 18)
        self.assertIsNone(second.started_at)
        self.assertEqual(
            second.with_timers_at(later).minutes_until_recharged, 7
        )
        self.assertIsNone(second.recharge_ends_at)

    async def test_supplied_state_uses_timeline_support_after_group_renewal(
        self,
    ) -> None:
        # Constructed renewals across the Classic tLine cutoff.
        self.reported = {"cleanMissionStatus": MISSION_STATUS}
        state = await self.client.state(self.first)
        self.shadow_reads.clear()
        self.timeline = {
            "ver": "2.5.0",
            "nMssn": 822,
            "event": [{"type": "fin"}],
        }
        for previous, renewed in ((2, 1), (1, 2)):
            login = login_response()
            login["robots"] = {
                "downstairs": {
                    "sku": "i710020",
                    "svcDeplId": "demo",
                    "password": "dummy",
                    "cap": {"tLine": previous},
                }
            }
            self.response_overrides["/v2/login"] = {
                **login,
                "connection_tokens": [{**self.tokens[0], "expires": 1}],
            }
            (retained,) = await self.client.robots(refresh=True)
            login["robots"]["downstairs"]["cap"] = {"tLine": renewed}
            self.response_overrides["/v2/login"] = {
                **login,
                "connection_tokens": self.tokens,
            }
            self.paths.clear()
            async with asyncio.timeout(8):
                job = await self.client.current_job(
                    retained, state=state, timeout=5
                )
            self.assertIs(job.state, state)
            self.assertEqual(self.shadow_reads, [])
            self.assertEqual(self.paths.count("/v2/login"), 1)
            if renewed == 1:
                self.assertIs(job.timeline_supported, False)
                self.assertIsNone(job.timeline)
                self.assertEqual(self.timeline_requests, [])
                self.assertEqual(self.connections, ["group-one"])
            else:
                self.assertIs(job.timeline_supported, True)
                self.assertEqual(present(job.timeline).number, 822)
                self.assertEqual(
                    self.timeline_requests,
                    ["test/robots/things/downstairs/mission/timeline/request"],
                )

    async def test_current_job_without_timeline_support_still_reads_state(
        self,
    ) -> None:
        self.reported = {
            "batPct": 50,
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "cycle": "clean",
                "phase": "charge",
                "nMssn": 9,
                "mssnStrtTm": 1699999940,
                "rechrgTm": 1700000060,
            },
        }
        # Construct a capability refresh at Classic's tLine cutoff.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"tLine": 1},
                },
            },
        }
        (limited,) = await self.client.robots(refresh=True)
        self.paths.clear()
        self.shadow_reads.clear()
        async with asyncio.timeout(8):
            job = await self.client.current_job(self.first, timeout=5)
        self.assertIs(job.timeline_supported, False)
        self.assertIsNone(job.timeline)
        self.assertEqual(job.elapsed_minutes, 1)
        self.assertIsNone(job.time_estimate)
        mission = present(job.mission)
        self.assertEqual(mission.phase, "charge")
        self.assertEqual(
            job.recharge_ends_at, datetime.fromtimestamp(1700000060, UTC)
        )
        self.assertEqual(job.minutes_until_recharged, 1)
        self.assertIsNone(job.active_target)
        self.assertIsNone(job.remaining_targets)
        self.assertIsNone(job.options)
        self.assertIsNone(job.interruption)
        self.assertIsNone(job.estimated_minutes_remaining)
        self.assertEqual(len(self.shadow_reads), 1)
        self.assertEqual(self.paths, [])
        self.assertTrue(self.messages.empty())
        self.assertEqual(self.timeline_requests, [])

        del self.response_overrides["/v2/login"]
        _ = await self.client.robots(refresh=True)
        self.shadow_reads.clear()
        self.timeline = {
            "ver": "2.12.3",
            "nMssn": 9,
            "event": [{"type": "fin"}],
        }
        resumed = await self.client.current_job(
            limited, timeout=5, state=job.state
        )
        self.assertIs(resumed.state, job.state)
        self.assertIs(resumed.timeline_supported, True)
        self.assertEqual(present(resumed.timeline).number, 9)
        self.assertEqual(self.shadow_reads, [])
        self.assertEqual(
            self.timeline_requests,
            ["test/robots/things/downstairs/mission/timeline/request"],
        )

    async def test_san_marino_live_timeline_resolves_legacy_room(self) -> None:
        # San Marino v324 capability and Classic's legacy string reader.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "robots": {
                "downstairs": {
                    "sku": "m610820",
                    "password": "dummy",
                    "cap": {"tLine": 2, "maps": 3},
                }
            },
            "connection_tokens": self.tokens,
        }
        self.timeline = {
            "ver": "2.0.0",
            "nMssn": 8,
            "event": [
                {
                    "type": "room",
                    "ts": 1700000000,
                    "room": {
                        "pmapId": "floor",
                        "pmapvId": "revision",
                        "regionId": "3",
                        "passCount": 1,
                    },
                }
            ],
        }
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            report = await self.client.mission_timeline(
                robot, timeout=5, resolve_names=True
            )
        target = present(report.active_target)
        self.assertIs(target.kind, AreaType.ROOM)
        self.assertEqual(target.name, "Kitchen")
        self.assertEqual(target.area_id, "3")
        self.assertIsNone(report.mission_id)

    async def test_wichita_history_without_live_timeline_capability(
        self,
    ) -> None:
        # Wichita 1.6.0 writes numeric region zero and string map IDs.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "robots": {
                "downstairs": {
                    "sku": "t721820",
                    "password": "dummy",
                    "cap": {"sched": 1},
                }
            },
            "connection_tokens": self.tokens,
        }
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION,
                "softwareVer": "wichita+1.6.0+fixture",
                "startTime": 1577880921,
                "durationM": 1,
                "runM": 1,
                "timeline": {
                    "ver": "2.0.0",
                    "nMssn": 1901,
                    "finEvents": [
                        {
                            "type": "room",
                            "ts": 1577880921,
                            "ets": 1577880981,
                            "room": {
                                "pmapId": "0",
                                "pmapvId": "0",
                                "regionId": 0,
                                "passCount": 1,
                                "status": 0,
                            },
                        }
                    ],
                },
            }
        ]
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            (mission,) = await self.client.mission_history(robot)
            job = await self.client.current_job(robot, timeout=5)
        (visit,) = present(mission.room_visits)
        self.assertEqual(visit.room_id, "0")
        self.assertEqual(visit.version.map_id, "0")
        self.assertEqual(visit.version.version_id, "0")
        self.assertEqual(visit.pass_count, 1)
        self.assertEqual(visit.elapsed.total_seconds(), 60)
        self.assertEqual(job.state.battery_percent, 76)
        self.assertIsNone(job.timeline_supported)
        self.assertIsNone(job.timeline)
        self.assertEqual(self.timeline_requests, [])

    async def test_upcoming_named_schedule_joins_clock_and_hold(self) -> None:
        await self.client.disconnect()
        robot_data = cast("LoginPayload", self.responses["/v2/login"])[
            "robots"
        ]["downstairs"]
        assert "cap" in robot_data and robot_data["cap"] is not None
        robot_data["cap"]["ns"] = 1
        await self.client.connect()
        robot, _ = await self.client.robots()
        base = "test/iot/things/downstairs/shadow/name/"
        self.shadow_reports = {
            base + "rw-schedule/get": {
                "cleanSchedule2": [
                    {
                        "enabled": True,
                        "type": 0,
                        "start": {"day": [1], "hour": 8, "min": 15},
                        "cmd": {
                            "command": "start",
                            "pmap_id": "floor",
                            "user_pmapv_id": "edited",
                            "regions": [{"type": "rid", "region_id": "3"}],
                        },
                    }
                ]
            },
            base + "rw-settings/get": {"schedHold": False},
            base + "ro-currentstate/get": {
                "tz": {"events": [{"dt": 0, "off": -300}]}
            },
        }
        async with asyncio.timeout(8):
            result = await self.client.upcoming_cleanings(
                robot,
                after=datetime(2026, 1, 5, 13, tzinfo=UTC),
                resolve_names=True,
            )
            self.assertIsNotNone(result)
            (start,) = present(result)
            self.assertEqual(
                start.starts_at.isoformat(), "2026-01-05T08:15:00-05:00"
            )
            (room,) = present(start.entry.command.targets)
            self.assertEqual(room.name, "Kitchen")
            self.assertCountEqual(
                self.shadow_reads, self.shadow_reports.keys()
            )
            self.paths.clear()
            after = datetime(2026, 1, 5, 13, tzinfo=UTC)
            outside = await self.client.upcoming_cleanings(
                robot,
                after=after,
                until=datetime(2026, 1, 5, 13, 15, tzinfo=UTC),
                resolve_names=True,
            )
            self.assertEqual(outside, ())
            self.assertEqual(self.paths, [])
            first, second = present(
                await self.client.upcoming_cleanings(
                    robot,
                    after=after,
                    until=datetime(2026, 1, 19, tzinfo=UTC),
                    resolve_names=True,
                )
            )
            self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
            self.assertIs(first.entry, second.entry)
            self.assertEqual(
                second.starts_at.isoformat(), "2026-01-12T08:15:00-05:00"
            )
            self.paths.clear()
            self.shadow_reports[base + "rw-settings/get"] = {"schedHold": True}
            self.shadow_reads.clear()
            self.assertEqual(
                await self.client.upcoming_cleanings(
                    robot, resolve_names=True
                ),
                (),
            )
            self.assertEqual(
                self.shadow_reads,
                [base + "rw-schedule/get", base + "rw-settings/get"],
            )
            self.assertEqual(self.paths, [])

            self.shadow_reports[base + "rw-schedule/get"] = {
                "cleanSchedule2": []
            }
            self.shadow_reads.clear()
            self.assertEqual(
                await self.client.upcoming_cleanings(
                    robot, resolve_names=True
                ),
                (),
            )
            self.assertEqual(self.shadow_reads, [base + "rw-schedule/get"])
            self.assertEqual(self.paths, [])
            self.assertTrue(self.messages.empty())

    async def test_upcoming_cli_groups_by_robot_and_keeps_local_offset(
        self,
    ) -> None:
        self.reported = {
            "cleanSchedule2": [
                {
                    "type": 0,
                    "enabled": True,
                    "start": {"day": [1], "hour": 8, "min": 15},
                    "cmd": {
                        "command": "start",
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "regions": [{"type": "rid", "region_id": "3"}],
                    },
                }
            ],
            "tz": {"events": [{"dt": 0, "off": 330}]},
            "schedHold": False,
        }
        self.shadow_reports["test/iot/things/upstairs/shadow/get"] = {
            "schedHold": True
        }
        self.responses["/v1/robots/downstairs/time-estimates"] = {
            "robot_id": "downstairs",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                {
                                    "estimate": 18,
                                    "unit": "minute",
                                    "confidence": "GOOD_CONFIDENCE",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                self.responses["/v1/user/households"] = []
                await _show(
                    self.client,
                    "upcoming",
                    show_estimates=True,
                    check_quiet_hours=True,
                )
        machine = io.StringIO()
        with redirect_stdout(machine):
            await _show(
                self.client,
                "upcoming",
                show_estimates=True,
                check_quiet_hours=True,
                json_output=True,
            )
        downstairs, upstairs = machine.getvalue().splitlines()
        self.assertIn('"estimated_minutes": 18', downstairs)
        self.assertIn('"during_quiet_hours": false', downstairs)
        self.assertIn('08:15:00+05:30"', downstairs)
        self.assertEqual(json.loads(upstairs)["upcoming"], [])
        self.assertIn("outside quiet hours", output.getvalue())
        self.assertIn("08:15+05:30", output.getvalue())
        self.assertIn("Kitchen", output.getvalue())
        self.assertIn("18 min", output.getvalue())
        self.assertIn("No active scheduled cleanings", output.getvalue())
        self.assertNotIn("/v1/robots/upstairs/time-estimates", self.paths)
        self.assertTrue(self.messages.empty())

    async def test_upcoming_quiet_hours_use_local_day_and_every_membership(
        self,
    ) -> None:
        self.reported = {
            "cleanSchedule2": [
                {
                    "type": 0,
                    "enabled": True,
                    "start": {"day": [0], "hour": hour, "min": 0},
                    "cmd": {"command": "start"},
                }
                for hour in (1, 7, 14)
            ],
            "tz": {"events": [{"dt": 0, "off": 330}]},
            "schedHold": False,
        }
        root = "/v1/user/households"
        self.responses[root] = [
            {
                "household_name": key,
                "household_id": key,
                "household_robots": [{"robot_id": unit}],
            }
            for key, unit in (
                ("first", "downstairs"),
                ("other", "upstairs"),
                ("last", "downstairs"),
            )
        ]

        def group(unit: str, key: str, once: bool = False):
            return {
                "household_schedule_id": key,
                "schedules": [
                    {
                        "schedule_id": key,
                        "options": {
                            "robot_id": unit,
                            "name": "private",
                            "enabled": True,
                            "frequency": "ONCE" if once else "WEEKLY",
                            "start": {
                                "day": [0] if once else [6],
                                "hour": 14 if once else 22,
                                "min": 0,
                            },
                            "end": {
                                "day": [0],
                                "hour": 16 if once else 7,
                                "min": 0,
                            },
                            "commands": [
                                {"command": {"command": cmd}}
                                for cmd in ("start_dnd", "pause", "dock")
                            ],
                            "end_commands": [
                                {"command": {"command": "stop_dnd"}}
                            ],
                        },
                    }
                ],
            }

        self.responses["/v1/households/first/settings/schedule"] = {
            "household_schedules": [
                group("upstairs", "foreign"),
                group("downstairs", "one", True),
            ]
        }
        self.responses["/v1/households/last/settings/schedule"] = {
            "household_schedules": [group("downstairs", "night")]
        }
        after = datetime(2026, 1, 3, 18, tzinfo=UTC)
        async with asyncio.timeout(8):
            plain = await self.client.upcoming_cleanings(
                self.first, after=after
            )
            self.assertNotIn(root, self.paths)
            self.assertEqual(
                [s.during_quiet_hours for s in plain or ()], [None] * 3
            )
            checked = await self.client.upcoming_cleanings(
                self.first, after=after, include_quiet_hours=True
            )
            self.assertEqual(
                [s.during_quiet_hours for s in checked or ()],
                [True, False, None],
            )
            self.assertNotIn(
                "/v1/households/other/settings/schedule", self.paths
            )
            self.assertEqual(self.paths.count(root), 1)
            self.reported["schedHold"] = True
            self.assertEqual(
                await self.client.upcoming_cleanings(
                    self.first, include_quiet_hours=True
                ),
                (),
            )
            self.assertEqual(self.paths.count(root), 1)
            self.assertTrue(self.messages.empty())

    async def test_upcoming_window_spans_two_weeks_with_one_snapshot(
        self,
    ) -> None:
        # Soho simulator clock and weekday mask, with a teammate target.
        self.reported = {
            "tz": {
                "events": [
                    {"dt": 1696161600, "off": 330},
                    {"dt": 1733054400, "off": 330},
                    {"dt": 0, "off": 0},
                ]
            },
            "schedHold": False,
            "cleanSchedule2": [
                {
                    "type": 0,
                    "enabled": True,
                    "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
                    "cmd": {
                        "command": "start",
                        "robot_id": "upstairs",
                        "pmap_id": "floor",
                        "regions": [{"region_id": "3", "type": "rid"}],
                    },
                },
                {
                    "type": 1,
                    "enabled": True,
                    "start": {"day": [0], "hour": 0, "min": 0},
                    "cmd": {"command": "start"},
                },
            ],
        }
        async with asyncio.timeout(8):
            starts = present(
                await self.client.upcoming_cleanings(
                    self.first,
                    resolve_names=True,
                    after=datetime(2026, 1, 2, 3, 30, tzinfo=UTC),
                    until=datetime(2026, 1, 12, 3, 30, tzinfo=UTC),
                )
            )
        self.assertNotIn("/v1/downstairs/pmaps", self.paths)
        (target,) = present(starts[1].entry.command.targets)
        self.assertIs(target.kind, AreaType.ROOM)
        self.assertIsNone(target.name)
        self.assertEqual(
            [start.starts_at.isoformat() for start in starts],
            [
                "2026-01-04T00:00:00+05:30",
                "2026-01-05T09:00:00+05:30",
                "2026-01-06T09:00:00+05:30",
                "2026-01-07T09:00:00+05:30",
                "2026-01-08T09:00:00+05:30",
                "2026-01-09T09:00:00+05:30",
            ],
        )
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/downstairs/shadow/get"]
        )

    async def test_household_plan_joins_group_quiet_hours_and_team(
        self,
    ) -> None:
        (home,) = parse_households(
            [
                {
                    "household_name": "Home",
                    "household_id": "home",
                    "household_robots": [
                        {"robot_id": "downstairs"},
                        {"robot_id": "upstairs"},
                    ],
                }
            ]
        )
        self.shadow_reports = {
            "test/iot/things/downstairs/shadow/get": {
                "schedHold": False,
                "tz": {"events": [{"dt": 0, "off": 60}]},
                "cleanSchedule2": [
                    {
                        "enabled": True,
                        "type": 0,
                        "start": {"day": [3], "hour": 9, "min": 0},
                        "cmd": {
                            "command": "start",
                            "params": {"team": {"team_id": "morning"}},
                        },
                    }
                ],
            },
            "test/iot/things/upstairs/shadow/get": {
                "schedHold": False,
                "tz": {"events": [{"dt": 0, "off": 0}]},
                "cleanSchedule": {
                    "cycle": ["none"] * 3 + ["start"] + ["none"] * 3,
                    "h": [8] * 7,
                    "m": [0] * 7,
                },
            },
        }
        options = {
            "robot_id": "downstairs",
            "enabled": True,
            "frequency": "WEEKLY",
            "start": {"day": [3], "hour": 9, "min": 0},
            "commands": [{"favorite_id": "breakfast"}],
        }
        quiet = {
            **options,
            "name": "Night",
            "start": {"day": [2], "hour": 23, "min": 0},
            "end": {"day": [3], "hour": 10, "min": 0},
            "commands": [
                {"command": {"command": cmd}}
                for cmd in ("start_dnd", "pause", "dock")
            ],
            "end_commands": [{"command": {"command": "stop_dnd"}}],
        }
        path = "/v1/households/home/settings/schedule"
        self.response_overrides[path] = {
            "household_schedules": [
                {
                    "household_schedule_id": key,
                    "schedules": [{"schedule_id": key, "options": item}],
                }
                for key, item in (
                    ("routine", options),
                    ("once", {**options, "frequency": "ONCE"}),
                    ("night", quiet),
                )
            ]
        }
        self.response_overrides["/v1/downstairs/team"] = {
            "teaming": {
                "primary": [
                    {
                        "secondary_robot_id": "mop",
                        "teaming_type": "scheduled",
                        "scheduled_data": {
                            "schedule": [
                                {
                                    "team_id": "morning",
                                    "cmd": {"command": "start"},
                                }
                            ]
                        },
                    }
                ]
            }
        }
        async with asyncio.timeout(8):
            plan = await self.client.household_plan(
                home,
                after=datetime(2026, 1, 5, tzinfo=UTC),
                until=datetime(2026, 1, 12, tzinfo=UTC),
            )
        smart, weekly, other = plan.starts
        self.assertEqual(
            [s.starts_at for s in plan.starts],
            [datetime(2026, 1, 7, 8, tzinfo=UTC)] * 3,
        )
        self.assertTrue(smart.simultaneous)
        self.assertTrue(weekly.simultaneous)
        self.assertTrue(weekly.during_quiet_hours)
        self.assertFalse(other.during_quiet_hours)
        self.assertFalse(other.simultaneous)
        (follow_up,) = weekly.follow_ups
        self.assertEqual(follow_up.secondary_robot_id, "mop")
        (undated,) = plan.undated
        self.assertFalse(undated.repeats_weekly)
        self.assertEqual(plan.unavailable_robot_ids, ())
        self.assertCountEqual(self.shadow_reads, self.shadow_reports.keys())
        self.assertEqual(self.paths.count(path), 1)
        self.assertTrue(self.messages.empty())

    async def test_upcoming_daily_schedule_uses_one_shared_get(self) -> None:
        self.reported = {
            "cleanSchedule": {
                "cycle": ["none"] * 6 + ["start"],
                "h": [9] * 7,
                "m": [30] * 7,
            },
            "tz": {"events": [{"dt": 0, "off": 60}]},
            "schedHold": False,
        }
        async with asyncio.timeout(8):
            result = await self.client.upcoming_cleanings(
                self.second, after=datetime(2026, 1, 3, 8, 30, tzinfo=UTC)
            )
        (start,) = present(result)
        self.assertEqual(
            start.starts_at.isoformat(), "2026-01-10T09:30:00+01:00"
        )
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/upstairs/shadow/get"]
        )
        self.assertTrue(self.messages.empty())

    async def test_schedule_cli_resolves_areas_and_reports_the_hold_separately(
        self,
    ) -> None:
        self.reported = {
            "schedHold": True,
            "cleanSchedule2": [
                {
                    "enabled": True,
                    "type": 0,
                    "start": {"day": [0, 2], "hour": 0, "min": 5},
                    "cmd": {
                        "command": "start",
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "regions": [
                            {"region_id": "3", "type": "rid"},
                            {"region_id": "3", "type": "zid"},
                        ],
                    },
                }
            ],
        }
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                await _show(self.client, "schedule")
        result = output.getvalue()
        self.assertEqual(result.count("Schedule hold  on"), 2)
        self.assertIn("Tuesday, Sunday  00:05  weekly  enabled", result)
        self.assertIn("Kitchen, Table", result)
        self.assertNotIn("edited", result)
        self.assertNotIn("/v1/upstairs/pmaps", self.paths)
        self.assertCountEqual(
            self.shadow_reads,
            [
                "test/iot/things/downstairs/shadow/get",
                "test/iot/things/upstairs/shadow/get",
            ],
        )
        self.assertTrue(self.messages.empty())

    def use_soho_login(self) -> None:
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "s955020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1, "sched": 2},
                }
            },
        }

    async def test_schedule_includes_the_reported_hold_on_request(
        self,
    ) -> None:
        # Soho simulator weekday start, with a hold applied independently.
        self.use_soho_login()
        base = "test/iot/things/downstairs/shadow/name/"
        schedule_get = base + "rw-schedule/get"
        settings_get = base + "rw-settings/get"
        self.shadow_reports[schedule_get] = {
            "cleanSchedule2": [
                {
                    "type": 0,
                    "enabled": True,
                    "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
                    "cmdStr": "{'command':'start'}",
                }
            ]
        }
        self.shadow_reports[settings_get] = {"schedHold": True}
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            schedule = await self.client.schedule(robot)
            self.assertIsNone(schedule.on_hold)
            self.assertIsNone(schedule.active_entries())
            self.assertEqual(self.shadow_reads, [schedule_get])
            self.shadow_reads.clear()
            held = await self.client.schedule(robot, include_hold=True)
            self.assertEqual(self.shadow_reads, [schedule_get, settings_get])
            self.assertIs(held.on_hold, True)
            self.assertEqual(held.active_entries(), ())
            (entry,) = present(held.entries)
            self.assertTrue(entry.enabled)
            self.assertEqual(entry.local_time, time(9))
            self.shadow_reports[settings_get] = {"schedHold": False}
            settings = await self.client.settings(robot)
            self.assertEqual(held.active_entries(settings), (entry,))
            self.assertTrue(self.messages.empty())

    async def test_schedule_cli_distinguishes_missing_and_empty(self):
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                await _show(self.client, "schedule")
                self.reported = {"cleanSchedule2": []}
                await _show(self.client, "schedule")
        self.assertEqual(output.getvalue().count("Schedule unavailable"), 2)
        self.assertEqual(output.getvalue().count("No scheduled cleanings"), 2)

    async def test_cli_watch_streams_json_and_closes_on_cancellation(self):
        written = asyncio.Event()

        class Output(io.StringIO):
            @override
            def write(self, value: str) -> int:
                count = super().write(value)
                if value.endswith("\n"):
                    written.set()
                return count

        self.reported = {"batPct": 0, "bin": {"present": True, "full": False}}
        output = Output()
        with redirect_stdout(output):
            task = asyncio.create_task(
                _show(
                    self.client,
                    "watch",
                    robot_name="Downstairs",
                    json_output=True,
                )
            )
            try:
                async with asyncio.timeout(8):
                    _ = await written.wait()
                    first = cast(
                        "StateLine",
                        json.loads(output.getvalue().splitlines()[0]),
                    )
                    self.assertEqual(first["name"], "Downstairs")
                    self.assertEqual(
                        present(first["state"])["battery_percent"], 0
                    )
                    self.assertIs(present(first["state"])["bin_full"], False)
                    self.assertIsNone(present(first["state"])["tank_level"])
                    self.assertEqual(
                        present(first["state"])["source"], "snapshot"
                    )
                    written.clear()
                    await self.publish_shadow_update(
                        {"reported": {"batPct": 77}}, 2
                    )
                    _ = await written.wait()
                    second = cast(
                        "StateLine",
                        json.loads(output.getvalue().splitlines()[1]),
                    )
                    self.assertEqual(
                        present(second["state"])["battery_percent"], 77
                    )
                    self.assertEqual(
                        present(second["state"])["source"], "patch"
                    )
            finally:
                _ = task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertFalse(self.client.connected)
        self.assertEqual(
            self.shadow_reads, ["test/iot/things/downstairs/shadow/get"]
        )
        self.assertTrue(self.messages.empty())

    async def test_live_mission_activity_and_raw_codes(self) -> None:
        # Android simulator startSpotCleaning and endJobWithDock reports.
        self.reported = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "cycle": "spot",
                "phase": "run",
            }
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as updates,
        ):
            starting = present((await anext(updates)).mission)
            self.assertIs(starting.cycle, MissionCycle.SPOT)
            self.assertIs(starting.phase, MissionPhase.RUNNING)
            await self.publish_shadow_update(
                {
                    "reported": {
                        "cleanMissionStatus": {
                            "cycle": "clean",
                            "phase": "hmUsrDock",
                        }
                    }
                },
                2,
            )
            returning = present((await anext(updates)).mission)
            self.assertIs(returning.cycle, MissionCycle.CLEAN)
            self.assertIs(returning.phase, MissionPhase.USER_DOCK_COMMAND)
            self.assertEqual(returning.raw_phase, "hmUsrDock")
            self.assertTrue(returning.returning)
            # An unfamiliar cycle retains its spelling across a partial update.
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": {"cycle": "future"}}}, 3
            )
            changed = present((await anext(updates)).mission)
            self.assertIs(changed.cycle, MissionCycle.UNKNOWN)
            self.assertEqual(changed.raw_cycle, "future")
            self.assertIs(changed.phase, MissionPhase.USER_DOCK_COMMAND)
            self.assertFalse(changed.known)

    async def test_cli_phase_label_and_original_json_code(self) -> None:
        # Android chargingError uses the long spelling.
        self.reported = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "phase": "chargingerror",
            }
        }
        display = io.StringIO()
        machine = io.StringIO()
        with redirect_stdout(display):
            await _show(self.client, "state", robot_name="Downstairs")
        with redirect_stdout(machine):
            await _show(
                self.client, "state", robot_name="Downstairs", json_output=True
            )
        self.assertIn("Phase Charging error", display.getvalue())
        self.assertIn('"phase": "chargingerror"', machine.getvalue())

    async def test_cli_state_and_lifetime_preserve_zero_values(self):
        self.reported = {
            "batPct": 0,
            "bbmssn": {"nMssn": 0},
            "dock": {"known": True, "state": 301},
        }
        output = io.StringIO()
        async with asyncio.timeout(8):
            with redirect_stdout(output):
                await _show(self.client, "state")
                await _show(self.client, "lifetime")
        result = output.getvalue()
        self.assertEqual(result.count("Battery 0%"), 2)
        self.assertEqual(
            result.count("Dock commands  evacuate, stop evacuation"), 2
        )
        self.assertEqual(result.count("Jobs 0"), 2)
        self.assertEqual(result.count("Runtime unknown"), 2)

    async def test_older_classics_operate_without_persistent_map_requests(
        self,
    ) -> None:
        # Constructed capability variants from Classic 7.18. The 9xx 2.4.6-3
        # shadow table includes cleanSchedule, binPause and schedHold.
        cases: tuple[
            tuple[
                str,
                CapabilityFields,
                tuple[bool | None, bool | None, bool | None],
            ],
            ...,
        ] = (
            ("R980020", {"maps": 1}, (True, False, False)),
            ("R960020", {"maps": 2}, (True, True, False)),
            ("R960020", {"maps": 4, "pmaps": 5}, (False, True, False)),
            ("e515020", {"maps": 0}, (False, False, False)),
            ("R675020", {}, (None, None, None)),
        )
        self.reported = {
            "binPause": True,
            "schedHold": False,
            "cleanSchedule": {
                "cycle": ["none", "clean"] + ["none"] * 5,
                "h": [0, 9] + [0] * 5,
                "m": [0, 30] + [0] * 5,
            },
        }
        self.response_overrides["/v1/robots/upstairs/parts"] = {
            "parts": [
                {"part_id": "filter", "count_type": "minutes", "counter": 0}
            ]
        }
        for sku, cap, expected in cases:
            with self.subTest(sku=sku, cap=cap):
                login = login_response()
                login["robots"] = {
                    "upstairs": {
                        "sku": sku,
                        "password": "dummy",
                        "svcDeplId": "demo",
                        "cap": cap,
                    }
                }
                login["connection_tokens"] = self.tokens
                self.response_overrides["/v2/login"] = login
                (robot,) = await self.client.robots(refresh=True)
                self.paths.clear()
                features = robot.capabilities
                self.assertEqual(
                    (
                        features.supports_static_maps,
                        features.supports_static_umf_maps,
                        features.supports_persistent_maps,
                    ),
                    expected,
                )
                self.assertIs(features.schedule_type, ScheduleType.ONCE_DAILY)
                async with asyncio.timeout(8):
                    await self.client.start(robot)
                    topic, body = await self.messages.get()
                    self.assertEqual(topic, "test/robots/things/upstairs/cmd")
                    self.assertIs(type(body.pop("time")), int)
                    self.assertEqual(
                        body, {"command": "start", "initiator": "rmtApp"}
                    )
                    settings = await self.client.settings(robot)
                    schedule = await self.client.schedule(
                        robot, resolve_names=True, include_hold=True
                    )
                self.assertIs(settings.pause_on_full_bin, True)
                (entry,) = present(schedule.active_entries())
                self.assertEqual(entry.days, {Day.MONDAY})
                self.assertEqual(entry.local_time, time(9, 30))
                self.assertIs(entry.command.name, CommandName.CLEAN)
                (job,) = await self.client.mission_history(
                    robot, resolve_names="historical"
                )
                self.assertEqual(job.number, 7)
                self.assertEqual(job.cleaning_minutes, 0)
                self.assertIsNone(job.visits)
                (part,) = await self.client.part_life(robot)
                self.assertEqual((part.part_id, part.counter), ("filter", 0))
                self.assertEqual(
                    self.paths,
                    [
                        "/v1/upstairs/missionhistory",
                        "/v1/robots/upstairs/parts",
                    ],
                )

    async def test_empty_map_inventory_preserves_persistent_capability(
        self,
    ) -> None:
        self.response_overrides["/v1/downstairs/pmaps"] = []
        self.assertEqual(await self.client.smart_maps(self.first), [])
        self.assertIs(self.first.capabilities.supports_persistent_maps, True)
        self.assertIs(self.first.capabilities.supports_clean_zones, True)

    async def test_start_uses_robot_preferences_by_default(self):
        async with asyncio.timeout(8):
            await self.client.start(self.second)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/upstairs/cmd")
            self.assertIs(type(body.pop("time")), int)
            self.assertEqual(body, {"command": "start", "initiator": "rmtApp"})

    async def test_tag_only_favorite_uses_map_without_area_lookups(
        self,
    ) -> None:
        # Construct the tags-only selection accepted by Classic 03d34f0c.
        command = {
            "command": "start",
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "ordered": 0,
            "regions": [{"type": "tag", "region_id": "3"}],
        }
        self.response_overrides["/v1/user/favorites"] = [
            {
                "favorite_id": "tagged",
                "name": "Tagged",
                "color": "#AE72A3",
                "commanddefs": [
                    {
                        **command,
                        "id": "1",
                        "robot_id": "downstairs",
                        "select_all": False,
                    }
                ],
            }
        ]
        self.paths.clear()
        (favorite,) = await self.client.favorites(resolve_names=True)
        self.assertEqual(self.paths, ["/v1/user/favorites"])
        self.paths.clear()
        prepared = await self.client.prepare_selection(self.first, favorite)
        floor = present(prepared.smart_map)
        self.assertEqual(floor.version, MapVersion("floor", "revision"))
        self.assertEqual(prepared.command.tag_ids, frozenset({"3"}))
        self.assertEqual(prepared.areas, ())
        expected = {**command, "favorite_id": "tagged"}
        self.assertEqual(prepared.to_payload(), expected)
        preview = await self.client.preview_selection(self.first, prepared)
        self.assertIs(preview.command, prepared.command)
        self.assertIsNone(preview.estimated_minutes)

        self.reported = {"cleanSchedule2": []}
        await self.client.add_scheduled_cleaning(
            self.first,
            ScheduledCleaning.weekly({Day.SUNDAY}, time(9), favorite=favorite),
            smart_maps=(floor,),
        )
        _, update = await self.messages.get()
        row = {
            "type": 0,
            "enabled": True,
            "start": {"day": [0], "hour": 9, "min": 0},
            "cmd": expected,
        }
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule2": [row]}}
        )
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

    async def test_favorite_tags_stay_separate_from_mapped_areas(self) -> None:
        # Construct overlapping IDs from Classic's CommandDef and Lewis tag reader.
        room = {"type": "rid", "region_id": "3"}
        zone = {"type": "zid", "region_id": "3"}
        tag = {"type": "tag", "region_id": "3"}
        self.response_overrides["/v1/user/favorites"] = [
            {
                "favorite_id": "weekend",
                "name": "Weekend",
                "color": "#AE72A3",
                "commanddefs": [
                    {
                        "command": "start",
                        "id": "1",
                        "robot_id": "downstairs",
                        "select_all": False,
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "ordered": 1,
                        "regions": [zone, tag, room, tag],
                    }
                ],
            }
        ]
        maps = await self.client.smart_maps(self.first)
        (favorite,) = await self.client.favorites(smart_maps=maps)
        self.paths.clear()
        (saved,) = favorite.commands
        self.assertEqual(saved.tag_ids, frozenset({"3"}))
        self.assertEqual(
            [target.name for target in present(saved.targets)],
            ["Table", "Kitchen"],
        )
        draft = await self.client.favorite_draft(favorite, smart_maps=maps)
        (cleaning,) = draft.cleanings
        self.assertEqual(cleaning.tag_ids, frozenset({"3"}))
        prepared = await self.client.prepare_selection(
            self.first, favorite, smart_maps=maps
        )
        self.assertEqual(len(prepared.areas), 2)
        self.assertEqual(prepared.command.favorite_id, "weekend")
        self.assertEqual(self.paths, [])

        self.reported = {"cleanSchedule2": []}
        await self.client.add_scheduled_cleaning(
            self.first,
            ScheduledCleaning.weekly(
                {Day.SATURDAY}, time(9), favorite=favorite
            ),
            smart_maps=maps,
        )
        _, update = await self.messages.get()
        row = {
            "type": 0,
            "enabled": True,
            "start": {"day": [6], "hour": 9, "min": 0},
            "cmd": {
                "command": "start",
                "favorite_id": "weekend",
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "ordered": 1,
                "regions": [zone, room, tag],
            },
        }
        self.assertEqual(prepared.to_payload(), row["cmd"])
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule2": [row]}}
        )
        self.reported = {"cleanSchedule2": [row]}
        schedule = await self.client.schedule(self.first, smart_maps=maps)
        (entry,) = present(schedule.entries_for_favorite(favorite))
        self.assertEqual(entry.command.tag_ids, frozenset({"3"}))
        self.assertEqual(
            [
                (area.kind, area.name)
                for area in present(entry.command.targets)
            ],
            [(AreaType.ZONE, "Table"), (AreaType.ROOM, "Kitchen")],
        )
        self.assertEqual(self.paths, [])

    async def test_favorite_fetches_only_required_maps_and_checks_revision(
        self,
    ):
        self.responses["/v1/user/favorites"] = [
            {
                "favorite_id": "morning",
                "commanddefs": [
                    {
                        "command": "start",
                        "robot_id": "downstairs",
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "ordered": 0,
                        "regions": [{"region_id": "3", "type": "zid"}],
                    }
                ],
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
        ]
        async with asyncio.timeout(8):
            targeted, whole = await self.client.favorites()
            path = "/v1/downstairs/pmaps"
            await self.client.start_favorite(self.second, whole)
            await self.messages.get()
            self.assertFalse(any(p.endswith("/pmaps") for p in self.paths))
            with self.assertRaisesRegex(ValueError, "matching current map"):
                await self.client.start_favorite(
                    self.first, targeted, smart_maps=[]
                )
            self.assertNotIn(path, self.paths)
            await self.client.start_favorite(self.first, targeted)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(
                body["regions"], [{"region_id": "3", "type": "zid"}]
            )
            self.assertEqual(body["user_pmapv_id"], "edited")
            cast("list[MapRecord]", self.responses[path])[0][
                "user_pmapv_id"
            ] = "new"
            with self.assertRaisesRegex(ValueError, "matching current map"):
                await self.client.start_favorite(self.first, targeted)
            self.assertEqual(self.paths.count(path), 2)
            self.assertTrue(self.messages.empty())

    async def test_whole_home_favorite_link_on_a_robot_without_maps(
        self,
    ) -> None:
        # Constructed from the separate Classic start and schedule writers.
        disabled = {
            **login_response(),
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"maps": 0, "sched": 1},
                }
            },
            "connection_tokens": self.tokens,
        }
        self.response_overrides["/v2/login"] = disabled
        self.response_overrides["/v1/user/favorites"] = [
            {
                "favorite_id": "home",
                "commanddefs": [
                    {
                        "id": "1",
                        "robot_id": "downstairs",
                        "command": "start",
                        "select_all": True,
                    }
                ],
            }
        ]
        self.reported = {"cleanSchedule2": []}
        async with asyncio.timeout(8):
            (favorite,) = await self.client.favorites()
            prepared = await self.client.prepare_selection(
                self.first, favorite
            )
            self.assertEqual(prepared.command.favorite_id, "home")
            (robot,) = await self.client.robots(refresh=True)
            _ = await self.client.start_favorite(self.first, favorite)
            _, immediate = await self.messages.get()
            self.assertEqual(immediate["command"], "start")
            self.assertNotIn("favorite_id", immediate)
            _ = await self.client.execute_selection(robot, prepared)
            _, previewed = await self.messages.get()
            self.assertEqual(previewed["favorite_id"], "home")
            monday = ScheduledCleaning.weekly(
                {Day.MONDAY}, time(8), favorite=favorite
            )
            friday = ScheduledCleaning.weekly(
                {Day.FRIDAY}, time(18, 30), favorite=favorite, enabled=False
            )
            await self.client.replace_schedule(robot, [monday, friday])
            _, update = await self.messages.get()

            self.response_overrides["/v2/login"] = {
                **disabled,
                "connection_tokens": [{**self.tokens[0], "expires": 1}],
            }
            _ = await self.client.robots(refresh=True)
            del self.response_overrides["/v2/login"]
            _ = await self.client.start_favorite(robot, favorite)
            _, restored = await self.messages.get()
            self.assertEqual(restored["favorite_id"], "home")

        command = {"command": "start", "favorite_id": "home"}
        expected = [
            {
                "enabled": True,
                "type": 0,
                "start": {"day": [1], "hour": 8, "min": 0},
                "cmd": command,
            },
            {
                "enabled": False,
                "type": 0,
                "start": {"day": [5], "hour": 18, "min": 30},
                "cmd": command,
            },
        ]
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule2": expected}}
        )
        self.assertNotIn("/v1/downstairs/pmaps", self.paths)

    async def test_weekly_favorites_resolve_one_map_and_preserve_options(self):
        self.responses["/v1/user/favorites"] = [
            {
                "favorite_id": "breakfast",
                "commanddefs": [
                    {
                        "id": "1",
                        "command": "start",
                        "robot_id": "downstairs",
                        "select_all": False,
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "ordered": 1,
                        "regions": [
                            {"region_id": "3", "type": "zid"},
                            {
                                "region_id": "3",
                                "type": "rid",
                                "params": {
                                    "twoPass": False,
                                    "noAutoPasses": True,
                                },
                            },
                        ],
                    }
                ],
            }
        ]
        async with asyncio.timeout(8):
            (favorite,) = await self.client.favorites()
            entries = [
                ScheduledCleaning.weekly(
                    {Day.MONDAY, Day.SUNDAY}, time(7, 30), favorite=favorite
                ),
                ScheduledCleaning.weekly(
                    {Day.FRIDAY}, time(8), favorite=favorite
                ),
            ]
            await self.client.replace_schedule(self.first, entries)
            path = "/v1/downstairs/pmaps"
            self.assertEqual(self.paths.count(path), 1)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            desired = cast("ShadowPublication", cast("object", body))["state"][
                "desired"
            ]
            assert "cleanSchedule2" in desired
            morning, friday = desired["cleanSchedule2"]
            self.assertEqual(
                morning["start"], {"day": [0, 1], "hour": 7, "min": 30}
            )
            self.assertEqual(friday["start"]["day"], [5])
            self.assertTrue(morning["enabled"])
            self.assertEqual(morning["type"], 0)
            assert "cmd" in morning and "cmd" in friday
            self.assertEqual(morning["cmd"], friday["cmd"])
            self.assertEqual(
                morning["cmd"],
                {
                    "command": "start",
                    "favorite_id": "breakfast",
                    "ordered": 1,
                    "pmap_id": "floor",
                    "user_pmapv_id": "edited",
                    "regions": [
                        {"region_id": "3", "type": "zid"},
                        {
                            "region_id": "3",
                            "type": "rid",
                            "params": {"twoPass": False, "noAutoPasses": True},
                        },
                    ],
                },
            )
            cast("list[MapRecord]", self.responses[path])[0][
                "user_pmapv_id"
            ] = "another"
            with self.assertRaisesRegex(ValueError, "matching current map"):
                await self.client.replace_schedule(self.first, entries)
            self.assertTrue(self.messages.empty())

    async def test_add_scheduled_favorite_preserves_existing_cleaning(
        self,
    ) -> None:
        current = {
            "enabled": True,
            "type": 1,
            "start": {"day": [1], "hour": 9, "min": 0},
            "cmd": {"command": "start", "favorite_id": "keep"},
        }
        self.reported = {"cleanSchedule2": [current]}
        self.response_overrides["/v1/user/favorites"] = [
            {
                "favorite_id": "evening",
                "commanddefs": [
                    {
                        "id": "1",
                        "robot_id": "downstairs",
                        "command": "start",
                        "select_all": False,
                        "ordered": 0,
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "regions": [{"region_id": "3", "type": "rid"}],
                    }
                ],
            }
        ]
        async with asyncio.timeout(8):
            (favorite,) = await self.client.favorites()
            await self.client.add_scheduled_cleaning(
                self.first,
                ScheduledCleaning.weekly(
                    {Day.MONDAY}, time(18), favorite=favorite
                ),
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(body["version"], 1)
            evening = {
                "type": 0,
                "enabled": True,
                "start": {"day": [1], "hour": 18, "min": 0},
                "cmd": {
                    "command": "start",
                    "favorite_id": "evening",
                    "ordered": 0,
                    "pmap_id": "floor",
                    "user_pmapv_id": "edited",
                    "regions": [{"region_id": "3", "type": "rid"}],
                },
            }
            expected = {"desired": {"cleanSchedule2": [current, evening]}}
            self.assertEqual(body["state"], expected)
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 1)

            (floor,) = await self.client.smart_maps(self.first)
            linked = ScheduledCleaning.weekly(
                {Day.MONDAY},
                time(18),
                areas=[floor.room("Kitchen")],
                favorite=favorite,
            )
            result = await self.client.execute_selection(
                self.first, linked, smart_maps=iter([floor])
            )
            assert_type(result, None)
            self.assertIsNone(result)
            _, update = await self.messages.get()
            self.assertEqual(update["state"], expected)
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 2)

    async def test_daredevil_team_starts_keep_distinct_command_objects(
        self,
    ) -> None:
        # Daredevil 2.6.6 sched=1 and the two Sapphire simulator team starts.
        login = login_response()
        login["robots"] = {
            "vacuum": {
                "sku": "i515020",
                "softwareVer": "daredevil+2.6.6+fixture",
                "password": "dummy",
                "cap": {"sched": 1, "team": 1},
            },
            "mop": {"sku": "m610020", "password": "dummy", "cap": {"team": 1}},
        }
        login["connection_tokens"] = [
            {
                "client_id": "primary",
                "iot_token": "dummy",
                "iot_signature": "dummy",
                "iot_authorizer_name": "demo",
                "devices": ["vacuum"],
                "expires": 2147483647,
            }
        ]
        self.response_overrides["/v2/login"] = login
        self.response_overrides["/v1/vacuum/team"] = {"teaming": {}}
        secondary = [
            {
                "team_id": key,
                "start": {"day": [day], "hour": 9, "minute": 0},
                "ignore_primary_failure": False,
                "cmd": {"command": "start"},
            }
            for day, key in ((3, "wed00001"), (1, "mon00001"))
        ]
        pair = {
            "secondary_robot_id": "mop",
            "teaming_type": "scheduled",
            "scheduled_data": {"schedule": secondary},
        }
        self.response_overrides["/v1/vacuum/team/config"] = {
            "teaming": {"primary": [pair]}
        }
        self.reported = {"cleanSchedule2": []}
        async with asyncio.timeout(8):
            mop, vacuum = await self.client.robots(refresh=True)
            entry = ScheduledCleaning.weekly(
                {Day.MONDAY, Day.WEDNESDAY}, time(9), enabled=False
            )
            with patch(
                "roombapy_cloud.teaming.choice", side_effect="mon00001wed00001"
            ):
                actions = await self.client.schedule_teaming(
                    vacuum,
                    entry,
                    Cleaning.for_home(mop),
                    ignore_primary_failure=False,
                )
            topic, update = await self.messages.get()
        self.assertEqual(topic, "test/iot/things/vacuum/shadow/update")
        self.assertEqual(
            [action.team_id for action in actions], ["mon00001", "wed00001"]
        )
        expected = [
            {
                "enabled": False,
                "type": 0,
                "start": {"day": [day], "hour": 9, "min": 0},
                "cmd": {
                    "command": "start",
                    "params": {"team": {"team_id": key}},
                },
            }
            for day, key in ((1, "mon00001"), (3, "wed00001"))
        ]
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule2": expected}}
        )

    async def test_replacement_uses_refreshed_schedule_format(self) -> None:
        # Construct a refresh from the shared layout to Soho's named schedule.
        self.use_soho_login()
        base = "test/iot/things/downstairs/shadow/name/rw-schedule"
        self.shadow_reports[base + "/get"] = {"cleanSchedule2": []}
        self.version = 17
        async with asyncio.timeout(8):
            _ = await self.client.robots(refresh=True)
            self.paths.clear()
            schedule = await self.client.schedule(
                self.first, resolve_names=True
            )
            entry = ScheduledCleaning.weekly({Day.WEDNESDAY}, time(9, 5))
            await self.client.replace_schedule(
                self.first, [entry], based_on=schedule
            )
            topic, update = await self.messages.get()
        self.assertEqual(self.paths, [])
        self.assertEqual(self.shadow_reads, [base + "/get"])
        self.assertEqual(topic, base + "/update")
        self.assertEqual(update["version"], 17)
        expected = {
            "enabled": True,
            "type": 0,
            "start": {"day": [3], "hour": 9, "min": 5},
            "cmdStr": "{'command': 'start'}",
        }
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule2": [expected]}}
        )

    async def test_replace_schedule_reuses_the_selected_version(self) -> None:
        self.reported = {"cleanSchedule2": []}
        self.version = 17
        async with asyncio.timeout(8):
            schedule = await self.client.schedule(self.first)
            entry = ScheduledCleaning.weekly({Day.SUNDAY}, time(7, 30))
            await self.client.replace_schedule(
                self.first, [entry], based_on=schedule
            )
            _, first = await self.messages.get()
            self.assertEqual(first["version"], 17)
            self.assertEqual(
                self.shadow_reads, ["test/iot/things/downstairs/shadow/get"]
            )
            self.version = 18
            self.reported = {
                "cleanSchedule2": [
                    {
                        "enabled": True,
                        "type": 0,
                        "cmd": {"command": "start"},
                        "start": {"day": [0], "hour": 7, "min": 30},
                    }
                ]
            }
            self.assertEqual(first["state"], {"desired": self.reported})
            await self.client.replace_schedule(self.first, [])
            _, cleared = await self.messages.get()
            self.assertEqual(cleared["version"], 18)
            self.assertEqual(
                cleared["state"], {"desired": {"cleanSchedule2": []}}
            )

    async def test_edit_and_remove_one_reported_cleaning(self) -> None:
        # Lewis simulator schedule, with the first room type omitted.
        mapped = {
            "type": 0,
            "enabled": False,
            "start": {"day": [0, 6], "hour": 18, "min": 0},
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "revision",
                "ordered": 1,
                "regions": [
                    {"region_id": "2"},
                    {"type": "rid", "region_id": "8"},
                    {"type": "rid", "region_id": "9"},
                ],
            },
        }
        other = {
            "type": 0,
            "enabled": False,
            "start": {"day": [1, 3, 5], "hour": 9, "min": 0},
            "cmd": {"command": "start"},
        }
        async with asyncio.timeout(8):
            self.reported = {"cleanSchedule2": [mapped, other]}
            schedule = await self.client.schedule(self.first)
            selected, _ = present(schedule.entries)
            rooms = present(selected.command.targets)
            self.assertIs(rooms[0].kind, AreaType.ROOM)
            self.reported = {"cleanSchedule2": [other, mapped]}
            self.version = 2
            await self.client.edit_scheduled_cleaning(
                self.first,
                selected,
                days={Day.TUESDAY},
                local_time=time(19, 30),
                repeats_weekly=False,
            )
            _, update = await self.messages.get()
            changed = {
                **mapped,
                "type": 1,
                "start": {"day": [2], "hour": 19, "min": 30},
            }
            self.assertEqual(update["version"], 2)
            self.assertEqual(
                update["state"],
                {"desired": {"cleanSchedule2": [other, changed]}},
            )
            self.version = 3
            self.reported = {"cleanSchedule2": [other, changed]}
            _, once = present((await self.client.schedule(self.first)).entries)
            self.assertFalse(once.repeats_weekly)
            await self.client.remove_scheduled_cleaning(self.first, once)
            _, removal = await self.messages.get()
            self.assertEqual(removal["version"], 3)
            self.assertEqual(
                removal["state"], {"desired": {"cleanSchedule2": [other]}}
            )

    async def test_edit_soho_preserves_encoded_preferences(self) -> None:
        # Soho simulator weekday start and embedded cleaning preferences.
        row = {
            "type": 0,
            "enabled": True,
            "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
            "cmdStr": (
                "{'command':'start','params':{'carpetBoost':true,'gentleMode':0,"
                "'noAutoPasses':true,'twoPass':false,'vacHigh':false}}"
            ),
        }
        # Mapped weekend start using the two Classic region reader branches.
        areas = (
            "'pmap_id': 'floor', 'regions': ["
            "{'params': {'twoPass': true}, 'region_id': '3'}, "
            "{'params': {'twoPass': false}, 'region_id': '3', 'type': 'zid'}]"
        )
        command = "{'command': 'start', " + areas + "}"
        linked = {
            "type": 0,
            "enabled": False,
            "start": {"day": [0, 6], "hour": 18, "min": 0},
            "cmdStr": "{'command': 'start', 'favorite_id': 'weekend', "
            + areas
            + "}",
        }
        async with asyncio.timeout(8):
            self.reported = {"cleanSchedule2": [row, linked]}
            schedule = await self.client.schedule(self.first)
            entry, saved = present(schedule.entries)
            (favorite,) = parse_favorites([{"favorite_id": "weekend"}])
            self.assertEqual(schedule.entries_for_favorite(favorite), (saved,))
            room, zone = present(saved.command.targets)
            self.assertIs(room.kind, AreaType.ROOM)
            self.assertIsNone(room.parameters)
            self.assertIs(zone.kind, AreaType.ZONE)
            self.assertIs(present(zone.parameters).two_pass, False)
            await self.client.edit_scheduled_cleaning(
                self.first, entry, local_time=time(7, 45)
            )
            _, update = await self.messages.get()
            expected = {
                **row,
                "start": {"day": [1, 2, 3, 4, 5], "hour": 7, "min": 45},
            }
            self.assertEqual(
                update["state"],
                {"desired": {"cleanSchedule2": [expected, linked]}},
            )
            self.version = 2
            self.reported = {"cleanSchedule2": [expected, linked]}
            count = await self.client.unlink_schedule_favorite(
                self.first, favorite
            )
            self.assertEqual(count, 1)
            _, unlinked = await self.messages.get()
            self.assertEqual(unlinked["version"], 2)
            detached = {**linked, "cmdStr": command}
            self.assertEqual(
                unlinked["state"],
                {"desired": {"cleanSchedule2": [expected, detached]}},
            )

    async def test_prepared_weekly_start_fills_only_selected_daily_slots(
        self,
    ) -> None:
        # Constructed Marconi week with a disabled time and an existing start.
        self.reported = {
            "cleanSchedule": {
                "cycle": [
                    "none",
                    "start",
                    "none",
                    "none",
                    "none",
                    "none",
                    "none",
                ],
                "h": [0, 8, 23, 0, 0, 0, 0],
                "m": [0, 30, 45, 0, 0, 0, 0],
            }
        }
        self.version = 17
        entry = ScheduledCleaning.weekly(
            {Day.SATURDAY, Day.SUNDAY}, time(6, 15)
        )
        async with asyncio.timeout(8):
            prepared = await self.client.prepare_selection(self.second, entry)
            self.assertIs(prepared.schedule, entry)
            _ = await self.client.execute_selection(self.second, prepared)
            topic, update = await self.messages.get()
        base = "test/iot/things/upstairs/shadow"
        self.assertEqual(self.shadow_reads, [base + "/get"])
        self.assertEqual(topic, base + "/update")
        self.assertEqual(update["version"], 17)
        expected = {
            "cycle": [
                "start",
                "start",
                "none",
                "none",
                "none",
                "none",
                "start",
            ],
            "h": [6, 8, 23, 0, 0, 0, 6],
            "m": [15, 30, 45, 0, 0, 0, 15],
        }
        self.assertEqual(
            update["state"], {"desired": {"cleanSchedule": expected}}
        )

    async def test_daily_edits_preserve_weekday_slots(self) -> None:
        # Seven fixed Sunday-first slots, including disabled times.
        daily = {
            "cycle": [
                "none",
                "clean",
                "quick",
                "start",
                "clean",
                "quick",
                "start",
            ],
            "h": [8, 0, 11, 9, 13, 15, 23],
            "m": [15, 0, 10, 0, 0, 0, 59],
        }
        async with asyncio.timeout(8):
            self.reported = {"cleanSchedule": daily}
            entries = present(
                (await self.client.schedule(self.second)).entries
            )
            await self.client.edit_scheduled_cleaning(
                self.second, entries[2], local_time=time(6, 30)
            )
            _, update = await self.messages.get()
            changed = {
                **daily,
                "h": [8, 0, 6, 9, 13, 15, 23],
                "m": [15, 0, 30, 0, 0, 0, 59],
            }
            self.assertEqual(
                update["state"], {"desired": {"cleanSchedule": changed}}
            )
            self.reported = {"cleanSchedule": changed}
            await self.client.remove_scheduled_cleaning(
                self.second, entries[1]
            )
            _, removal = await self.messages.get()
            cleared = {
                **changed,
                "cycle": [
                    "none",
                    "none",
                    "quick",
                    "start",
                    "clean",
                    "quick",
                    "start",
                ],
            }
            self.assertEqual(
                removal["state"], {"desired": {"cleanSchedule": cleared}}
            )

    async def test_disable_reported_cleaning_preserves_favorite_link(self):
        row = {
            "enabled": True,
            "type": 0,
            "start": {"day": [0], "hour": 10, "min": 0},
            "cmd": {"command": "start", "favorite_id": "morning"},
        }
        self.reported = {"cleanSchedule2": [row]}
        async with asyncio.timeout(8):
            (entry,) = present(
                (await self.client.schedule(self.first)).entries
            )
            await self.client.set_scheduled_cleaning_enabled(
                self.first, entry, enabled=False
            )
            _, body = await self.messages.get()
            self.assertEqual(body["version"], 1)
            self.assertEqual(
                cast("ShadowPublication", cast("object", body))["state"][
                    "desired"
                ],
                {"cleanSchedule2": [{**row, "enabled": False}]},
            )

    async def test_weekly_named_areas_and_empty_selection(self):
        async with asyncio.timeout(8):
            (floor,) = await self.client.smart_maps(self.first)
            with self.assertRaises(ValueError):
                ScheduledCleaning.weekly({Day.MONDAY}, time(8), areas=[])
            with self.assertRaises(ValueError):
                ScheduledCleaning.weekly({Day.MONDAY}, time(8), ordered=True)
            entry = ScheduledCleaning.weekly(
                {Day.WEDNESDAY},
                time(9),
                areas=[floor.room("Kitchen"), floor.zone("Table")],
                ordered=True,
            )
            await self.client.replace_schedule(self.first, [entry])
            _, body = await self.messages.get()
            desired = cast("ShadowPublication", cast("object", body))["state"][
                "desired"
            ]
            assert "cleanSchedule2" in desired
            (row,) = desired["cleanSchedule2"]
            assert "cmd" in row
            assert "regions" in row["cmd"] and "ordered" in row["cmd"]
            self.assertEqual(
                row["cmd"]["regions"],
                [
                    {"region_id": "3", "type": "rid"},
                    {"region_id": "3", "type": "zid"},
                ],
            )
            self.assertEqual(row["cmd"]["ordered"], 1)
            self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 1)

    async def test_preview_and_execution_share_typed_cleaning_selections(
        self,
    ) -> None:
        path = "/v1/robots/downstairs/time-estimates"
        self.responses[path] = {
            "robot_id": "downstairs",
            "time_estimates": [
                {
                    "unit": "minute",
                    "estimate": 50,
                    "confidence": "GOOD_CONFIDENCE",
                },
                {
                    "unit": "minute",
                    "estimate": 70,
                    "confidence": "GOOD_CONFIDENCE",
                    "params": {"twoPass": True, "noAutoPasses": True},
                },
            ],
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                {
                                    "unit": "minute",
                                    "estimate": 12,
                                    "confidence": "GOOD_CONFIDENCE",
                                },
                                {
                                    "unit": "minute",
                                    "estimate": 20,
                                    "confidence": "GOOD_CONFIDENCE",
                                    "params": {
                                        "twoPass": True,
                                        "noAutoPasses": True,
                                    },
                                },
                            ],
                        }
                    ],
                    "zones": [
                        {
                            "zone_id": "3",
                            "time_estimates": [
                                {
                                    "unit": "minute",
                                    "estimate": 4,
                                    "confidence": "GOOD_CONFIDENCE",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        double = CleaningPreferences(passes=CleaningPasses.DOUBLE)
        single = CleaningPreferences(passes=CleaningPasses.SINGLE)

        def body_without_time(body: dict[str, object]) -> dict[str, object]:
            result = dict(body)
            result.pop("time")
            result.pop("initiator")
            return result

        async with asyncio.timeout(8):
            maps = await self.client.smart_maps(self.first)
            (floor,) = maps
            estimates = await self.client.time_estimates(self.first)

            home = Cleaning.for_home(self.first, preferences=double)
            home_preview = await self.client.preview_selection(
                self.first, home, estimates=estimates
            )
            self.assertEqual(home_preview.estimated_minutes, 70)
            self.assertIs(
                present(present(home_preview.command).parameters).passes,
                CleaningPasses.DOUBLE,
            )
            await self.client.execute_selection(self.first, home)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(
                body_without_time(body),
                {
                    "command": "start",
                    "params": {"twoPass": True, "noAutoPasses": True},
                },
            )
            self.assertEqual(
                home_preview.command,
                read_command(
                    cast(
                        "CommandPayload",
                        cast("object", body_without_time(body)),
                    )
                ),
            )

            areas = Cleaning.for_areas(
                self.first,
                [
                    floor.room("Kitchen", preferences=double),
                    floor.zone("Table"),
                ],
                ordered=True,
                preferences=single,
            )
            area_preview = await self.client.preview_selection(
                self.first, areas, estimates=estimates
            )
            self.assertEqual(area_preview.estimated_minutes, 24)
            self.assertEqual(
                [item.area.name for item in area_preview.areas],
                ["Kitchen", "Table"],
            )
            await self.client.execute_selection(self.first, areas)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            expected_area: CommandPayload = {
                "command": "start",
                "params": {"twoPass": False, "noAutoPasses": True},
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "ordered": 1,
                "regions": [
                    {
                        "region_id": "3",
                        "type": "rid",
                        "params": {
                            "twoPass": True,
                            "noAutoPasses": True,
                        },
                    },
                    {"region_id": "3", "type": "zid"},
                ],
            }
            self.assertEqual(body_without_time(body), expected_area)
            self.assertEqual(
                area_preview.command,
                read_command(expected_area),
            )

            (favorite,) = parse_favorites(
                [
                    {
                        "favorite_id": "favorite",
                        "commanddefs": [
                            {
                                "command": "start",
                                "robot_id": "downstairs",
                                "id": "1",
                                "select_all": False,
                                "ordered": 1,
                                "pmap_id": "floor",
                                "pmapv_id": "revision",
                                "user_pmapv_id": "edited",
                                "params": {
                                    "twoPass": False,
                                    "noAutoPasses": True,
                                },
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
                ],
                smart_maps=maps,
            )
            prepared = await self.client.prepare_selection(
                self.first, favorite, smart_maps=maps
            )
            favorite_preview = await self.client.preview_selection(
                self.first,
                prepared,
                estimates=estimates,
            )
            self.assertIs(favorite_preview.command, prepared.command)
            self.assertEqual(favorite_preview.estimated_minutes, 24)
            self.assertEqual(
                [item.area.name for item in favorite_preview.areas],
                ["Table", "Kitchen"],
            )
            exported = prepared.to_payload()
            exported["favorite_id"] = "different"
            exported.pop("regions").reverse()
            exported.pop("params")["twoPass"] = True
            await self.client.execute_selection(self.first, prepared)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            expected_favorite: CommandPayload = {
                **expected_area,
                "favorite_id": "favorite",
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
            self.assertEqual(body_without_time(body), expected_favorite)
            self.assertEqual(
                favorite_preview.command,
                read_command(expected_favorite),
            )

            scheduled = ScheduledCleaning.weekly(
                {Day.MONDAY},
                time(7, 30),
                areas=[
                    floor.room("Kitchen", preferences=double),
                    floor.zone("Table"),
                ],
                ordered=True,
                preferences=single,
            )
            prepared = await self.client.prepare_selection(
                self.first, scheduled, smart_maps=maps
            )
            scheduled_preview = await self.client.preview_selection(
                self.first,
                prepared,
                estimates=estimates,
            )
            self.assertIs(scheduled_preview.command, prepared.command)
            self.assertEqual(scheduled_preview.estimated_minutes, 24)
            self.reported = {"cleanSchedule2": []}
            await self.client.execute_selection(self.first, prepared)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            desired = cast("ShadowPublication", cast("object", body))["state"][
                "desired"
            ]
            assert "cleanSchedule2" in desired
            (row,) = desired["cleanSchedule2"]
            assert "cmd" in row
            self.assertEqual(row["cmd"], expected_area)
            self.assertEqual(
                scheduled_preview.command,
                read_command(row["cmd"]),
            )
        self.assertTrue(self.messages.empty())

    async def test_marconi_live_and_finished_mission_counters(self) -> None:
        # Android simulator runs 138 and 178 with Marconi area fields.
        # Omit one optional time counter from each history row.
        self.response_overrides["/v1/downstairs/missionhistory"] = [
            {
                **MISSION,
                "softwareVer": "marconi+3.2.9+fixture",
                "nMssn": 138,
                "startTime": 1642269627,
                "timestamp": 1642274272,
                "sqft": 4,
                "runM": 4,
                "pauseM": 71,
                "durationM": 75,
            },
            {
                **MISSION,
                "softwareVer": "marconi+3.5.52+fixture",
                "nMssn": 178,
                "initiator": "localApp",
                "startTime": 1553686455,
                "timestamp": 1553686695,
                "sqft": 0,
                "runM": 4,
                "chrgM": 0,
                "durationM": 4,
            },
        ]
        history = await self.client.mission_history(self.first)
        for number, live_area, final_area, duration in (
            (138, 3, 4, 75),
            (178, 0, 0, 4),
        ):
            self.reported = {
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "run",
                    "nMssn": number,
                    "sqft": live_area,
                    "mssnM": 3,
                }
            }
            state = await self.client.state(self.first)
            status = present(state.mission)
            self.assertEqual(status.area_sqft, live_area)
            self.assertEqual(status.mission_minutes, 3)
            finished = present(state.match_history(history).mission)
            self.assertEqual(finished.area_sqft, final_area)
            self.assertEqual(finished.cleaning_minutes, 4)
            self.assertEqual(finished.duration_minutes, duration)

    async def test_reported_mission_area_is_independent_of_lifetime_area(
        self,
    ) -> None:
        # Lewis simulator counters followed by a constructed patch sequence.
        self.reported = {
            "cleanMissionStatus": {
                **MISSION_STATUS,
                "phase": "stop",
                "initiator": "manual",
                "nMssn": 234,
                "mssnM": 17,
                "sqft": 70,
            },
            "bbrun": {"hr": 145, "min": 40, "sqft": 461},
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
        ):
            self.assertEqual(
                present((await anext(states)).mission).area_sqft, 70
            )
            totals = await self.client.lifetime(self.first)
            self.assertEqual(totals.area_sqft, 46100)
            await self.publish_shadow_update({"reported": {"batPct": 75}}, 2)
            self.assertEqual(
                present((await anext(states)).mission).area_sqft, 70
            )
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": {"sqft": 0}}}, 3
            )
            self.assertEqual(
                present((await anext(states)).mission).area_sqft, 0
            )
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": {"sqft": None}}}, 4
            )
            self.assertIsNone(present((await anext(states)).mission).area_sqft)

    async def test_aero_job_and_docking_totals(
        self,
    ) -> None:
        # Marconi 3.5.62 e5 writer with constructed counters.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "e510020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                },
            },
        }
        (robot,) = await self.client.robots(refresh=True)
        self.reported = {
            "bbmssn": {
                "nMssn": 128,
                "nMssnOK": 61,
                "nMssnF": 67,
                "aMssnM": 32,
                "nMssnC": 0,
                "aCycleM": 0,
            },
            "bbchg3": {"nAvail": 76, "estCap": 1892},
        }
        self.paths.clear()
        async with asyncio.timeout(8):
            totals = await self.client.lifetime(robot, include_reports=True)
        self.assertEqual(self.paths, [])
        self.assertEqual(totals.dockings, 76)
        self.assertIsNone(totals.average_charge_minutes)
        self.assertIsNone(totals.docked_hours)
        self.assertIsNone(totals.evacuations)
        self.assertEqual(totals.completed_jobs, 61)
        self.assertEqual(totals.failed_jobs, 67)
        self.assertEqual(totals.cancelled_jobs, 0)
        self.assertEqual(totals.cleaning_jobs, 128)
        self.assertEqual(totals.average_minutes_per_job, 32)

    async def test_lifetime_prefers_robot_evacuations_over_dock_totals(
        self,
    ) -> None:
        # Lewis runtime with two constructed dock lifetime reports.
        run = {"hr": 145, "min": 40, "sqft": 461, "nScrubs": 236}
        self.reported = {"bbrun": run}
        counters = {
            "dockVer": "fixture",
            "totalEvacTime": 500,
            "numDocks": 201,
            "motorCount": 99,
            "evacsSinceBagFull": 0,
        }
        self.response_overrides["/v1/evachistory"] = {
            "EvacReports": [],
            "LifetimeData": [
                {**counters, "dockId": "one", "totalEvacs": 120},
                {**counters, "dockId": "two", "totalEvacs": 9},
            ],
        }
        self.paths.clear()
        plain = await self.client.lifetime(self.first)
        self.assertIsNone(plain.evacuations)
        self.assertEqual(self.paths, [])
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_lifetime(self.first, include_reports=True)
            ) as updates,
        ):
            initial = await anext(updates)
            self.assertIsNone(initial.robot_evacuations)
            self.assertEqual(initial.evacuations, 129)
            history = present(initial.dock_history)
            self.assertEqual(history.reports, ())
            self.assertEqual(self.paths, ["/v1/evachistory"])
            await self.publish_shadow_update(
                {"reported": {"bbmssn": {"nMssn": 128}}}, 2
            )
            changed = await anext(updates)
            self.assertEqual(changed.cleaning_jobs, 128)
            self.assertEqual(changed.evacuations, 129)
            self.assertIs(changed.dock_history, history)
            for version, count in ((3, 0), (4, 144)):
                await self.publish_shadow_update(
                    {"reported": {"bbrun": {"nEvacs": count}}}, version
                )
                updated = await anext(updates)
                self.assertEqual(updated.evacuations, count)
                self.assertIs(updated.dock_history, history)
                self.assertEqual(updated.runtime_minutes, 8740)
        combined = plain.with_dock_history(history)
        self.assertEqual(combined.evacuations, 129)
        self.assertIs(combined.dock_history, history)
        self.assertIsNone(plain.evacuations)
        reused = await self.client.lifetime(self.first, dock_history=history)
        self.assertIs(reused.dock_history, history)
        self.assertEqual(reused.evacuations, 129)
        self.reported = {"bbrun": {**run, "nEvacs": 0}}
        measured = await self.client.lifetime(self.first, include_reports=True)
        self.assertEqual(measured.evacuations, 0)
        self.assertEqual(self.paths, ["/v1/evachistory"])

    async def test_empty_dock_lifetime_is_a_zero_total(self) -> None:
        self.reported = {"bbrun": {"hr": 145, "min": 40, "sqft": 461}}
        self.response_overrides["/v1/evachistory"] = {
            "EvacReports": [],
            "LifetimeData": [],
        }
        self.paths.clear()
        totals = await self.client.lifetime(self.first, include_reports=True)
        self.assertIsNone(totals.robot_evacuations)
        self.assertEqual(totals.evacuations, 0)
        self.assertEqual(self.paths, ["/v1/evachistory"])

    async def test_soho_lifetime_tracks_each_named_shadow(self) -> None:
        # Android Soho snapshot followed by constructed single-field patches.
        self.use_soho_login()
        (robot,) = await self.client.robots(refresh=True)
        base = "test/iot/things/downstairs/shadow/name/"
        current = base + "ro-currentstate"
        stats = base + "ro-stats"
        self.shadow_reports[current + "/get"] = {
            "runtimeStats": {"hr": 96, "min": 43, "sqft": 295}
        }
        self.shadow_reports[stats + "/get"] = {
            "bbrun": {"nEvacs": 384, "nScrubs": 111},
            "bbmssn": {"nMssn": 593, "aMssnM": 108},
        }
        self.paths.clear()
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_lifetime(robot, include_reports=True)
            ) as updates,
        ):
            initial = await anext(updates)
            self.assertEqual(initial.runtime_minutes, 5803)
            self.assertEqual(initial.area_sqft, 29500)
            self.assertEqual(initial.evacuations, 384)
            await self.publish_shadow_update(
                {"reported": {"runtimeStats": {"min": 44}}}, 2, base=current
            )
            running = await anext(updates)
            self.assertEqual(running.runtime_minutes, 5804)
            self.assertEqual(running.evacuations, 384)
            self.assertGreater(
                running.runtime_snapshot_at, running.statistics_snapshot_at
            )
            await self.publish_shadow_update(
                {"reported": {"bbrun": {"nEvacs": 385}}}, 2, base=stats
            )
            docked = await anext(updates)
            self.assertEqual(docked.evacuations, 385)
            self.assertEqual(docked.runtime_minutes, 5804)
            self.assertEqual(docked.area_sqft, 29500)
            self.assertEqual(docked.dirt_events, 111)
            self.assertEqual(docked.cleaning_jobs, 593)
        self.assertCountEqual(
            self.shadow_reads, [current + "/get", stats + "/get"]
        )
        self.assertEqual(self.paths, [])

    async def test_shared_lifetime_updates_end_on_disconnect(self) -> None:
        # Marconi 3.2.7 report layout with constructed counters.
        async with asyncio.timeout(8):
            self.reported = {
                "bbrun": {"hr": 2, "min": 3, "nScrubs": 5, "sqft": 0},
                "bbmssn": {
                    "aMssnM": 17,
                    "nMssnF": 1,
                    "nMssnOk": 6,
                    "nMssn": 7,
                    "nMssnC": 0,
                    "aCycleM": 0,
                },
            }
            updates = self.client.watch_lifetime(self.second)
            initial = await anext(updates)
            self.assertEqual(initial.runtime_minutes, 123)
            self.assertEqual(initial.area_sqft, 0)
            self.assertEqual(initial.cleaning_jobs, 7)
            self.assertEqual(initial.completed_jobs, 6)
            self.assertIsNone(initial.dockings)
            await self.publish_shadow_update(
                {"reported": {"bbmssn": {"nMssn": 8, "nMssnOk": 7}}},
                2,
                base="test/iot/things/upstairs/shadow",
            )
            changed = await anext(updates)
            self.assertEqual(changed.runtime_minutes, 123)
            self.assertEqual(changed.cleaning_jobs, 8)
            self.assertEqual(changed.completed_jobs, 7)
            self.assertEqual(changed.failed_jobs, 1)
            self.assertEqual(changed.cancelled_jobs, 0)
            waiting = asyncio.create_task(anext(updates, None))
            await self.client.disconnect()
            self.assertIsNone(await waiting)

    async def test_additional_mapping_run_uses_active_revision(self):
        async with asyncio.timeout(8):
            (floor,) = await self.client.smart_maps(self.first)
            await self.client.start_mapping_run(self.first, floor)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertIs(type(body.pop("time")), int)
            command = cast("CommandPayload", cast("object", body))
            assert "params" in command and "learnOneMore" in command["params"]
            self.assertIs(type(command["params"]["learnOneMore"]), int)
            self.assertEqual(
                body,
                {
                    "command": "train",
                    "initiator": "rmtApp",
                    "params": {"learnOneMore": 1},
                    "pmap_id": "floor",
                    "user_pmapv_id": "revision",
                },
            )
            self.reported = {"lastCommand": command}
            recorded = present(await self.client.last_command(self.first))
            params = present(recorded.parameters)
            self.assertIs(params.additional_mapping, True)
            self.assertFalse(params.has_unknown_options)

    async def test_cleaning_while_extending_a_map(self):
        async with asyncio.timeout(8):
            with self.assertRaisesRegex(ValueError, "map"):
                await self.client.start_mapping_run(self.first, clean=True)
            self.assertEqual(self.connections, [])
            (floor,) = await self.client.smart_maps(self.first)
            await self.client.start_mapping_run(self.first, floor, clean=True)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertIs(type(body.pop("time")), int)
            command = cast("CommandPayload", cast("object", body))
            assert "params" in command and "learnOneMore" in command["params"]
            self.assertIs(type(command["params"]["learnOneMore"]), int)
            self.assertEqual(
                body,
                {
                    "command": "start",
                    "initiator": "rmtApp",
                    "params": {"learnOneMore": 1},
                    "pmap_id": "floor",
                    "user_pmapv_id": "revision",
                },
            )

    async def test_mapping_uses_capabilities_from_renewed_authorization(
        self,
    ) -> None:
        # Classic training request after a constructed authorization renewal.
        login = login_response()
        login["robots"] = {
            "downstairs": {
                "sku": "i710020",
                "svcDeplId": "demo",
                "password": "dummy",
            }
        }
        self.response_overrides["/v2/login"] = {
            **login,
            "connection_tokens": [{**self.tokens[0], "expires": 1}],
        }
        (retained,) = await self.client.robots(refresh=True)
        self.assertIsNone(retained.capabilities.supports_persistent_maps)
        login["robots"]["downstairs"]["cap"] = {"maps": 3, "ns": 1}
        self.response_overrides["/v2/login"] = {
            **login,
            "connection_tokens": self.tokens,
        }
        self.paths.clear()
        settings = "test/iot/things/downstairs/shadow/name/rw-settings/get"
        self.shadow_reports[settings] = {"pmapLearningAllowed": True}
        async with asyncio.timeout(8):
            await self.client.start_mapping_run(retained)
            topic, body = await self.messages.get()
        self.assertEqual(topic, "test/robots/things/downstairs/cmd")
        self.assertEqual(body["command"], "train")
        self.assertEqual(body["initiator"], "rmtApp")
        self.assertEqual(self.shadow_reads, [settings])
        self.assertEqual(self.connections, ["group-one"])
        self.assertEqual(self.paths.count("/v2/login"), 1)
        self.assertTrue(self.messages.empty())

    async def test_mapping_run_preserves_learning_unless_enabled(self):
        async with asyncio.timeout(8):
            with self.assertRaisesRegex(ValueError, "Persistent maps"):
                await self.client.start_mapping_run(
                    self.second, enable_map_learning=True
                )
            self.assertEqual(self.connections, [])
            cases: tuple[dict[str, object], ...] = (
                {},
                {"pmapLearningAllowed": False},
            )
            for reported in cases:
                self.reported = reported
                with self.assertRaisesRegex(ValueError, "enable_map_learning"):
                    await self.client.start_mapping_run(self.first)

            await self.client.start_mapping_run(
                self.first, enable_map_learning=True
            )
            self.assertEqual(
                await self.messages.get(),
                (
                    "test/iot/things/downstairs/shadow/update",
                    {"state": {"desired": {"pmapLearningAllowed": True}}},
                ),
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "train")
            self.assertEqual(body["initiator"], "rmtApp")
            self.assertEqual(set(body), {"time", "command", "initiator"})

            self.reported = {"pmapLearningAllowed": True}
            await self.client.start_mapping_run(self.first)
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "train")

    async def test_named_commands_send_one_request_to_the_selected_robot(self):
        async with asyncio.timeout(8):
            for send, robot, expected in (
                (self.client.pause, self.first, "pause"),
                (self.client.resume, self.second, "resume"),
                (self.client.stop, self.first, "stop"),
                (self.client.dock, self.second, "dock"),
                (self.client.find, self.first, "find"),
                (self.client.spot, self.second, "spot"),
            ):
                await send(robot)
                topic, body = await self.messages.get()
                self.assertEqual(
                    topic, f"test/robots/things/{robot.robot_id}/cmd"
                )
                self.assertIs(type(body.pop("time")), int)
                self.assertEqual(
                    body, {"command": expected, "initiator": "rmtApp"}
                )

    async def test_congo_schedule_and_last_command_keep_plate_settings(
        self,
    ) -> None:
        # Constructed from Congo 1.1.22 schedule, settings and command writers.
        login = login_response()
        login["robots"] = {
            "combo": {
                "sku": "Y014020",
                "password": "dummy",
                "cap": {"ns": 1, "sched": 2, "suctionLvl": 3, "ppWetLvl": 3},
            }
        }
        login["connection_tokens"] = [
            {
                "client_id": "combo",
                "iot_token": "dummy",
                "iot_signature": "dummy",
                "iot_authorizer_name": "demo",
                "devices": ["combo"],
                "expires": 2147483647,
            }
        ]
        self.response_overrides["/v2/login"] = login
        base = "test/iot/things/combo/shadow/name/"
        self.shadow_reports[base + "rw-schedule/get"] = {
            "cleanSchedule2": [
                {
                    "enabled": True,
                    "type": 0,
                    "start": {"day": [1], "hour": 9, "min": 0},
                    "cmdStr": (
                        "{'command':'start','params':{'suctionLevel':3,"
                        "'padWetness':{'padPlate':2}}}"
                    ),
                }
            ]
        }
        self.shadow_reports[base + "rw-settings/get"] = {
            "suctionLevel": 1,
            "padWetness": {"padPlate": 3},
        }
        self.shadow_reports[base + "rw-software/get"] = {
            "lastCommand": {
                "command": "start",
                "params": {"suctionLevel": 2, "padWetness": {"padPlate": 1}},
            }
        }
        # A manual start gets its own command in the mission report.
        self.response_overrides["/v1/combo/missionhistory"] = [
            {
                **MISSION,
                "softwareVer": "congo+1.1.22+fixture",
                "missionId": "manual-run",
                "initiator": "manual",
                "startTime": 1577880981,
                "cmd": {
                    "command": "start",
                    "initiator": "manual",
                    "time": 1577880981,
                },
            }
        ]
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            (entry,) = present((await self.client.schedule(robot)).entries)
            scheduled = present(entry.command.parameters)
            self.assertIs(scheduled.suction_level, SuctionLevel.HIGH)
            self.assertIs(scheduled.pad_plate_wetness, PadWetness.MODERATE)
            self.assertIsNone(scheduled.reusable_pad_wetness)
            self.assertIsNone(scheduled.disposable_pad_wetness)
            settings = await self.client.settings(robot)
            self.assertIs(settings.suction_level, SuctionLevel.LOW)
            self.assertIs(settings.pad_plate_wetness, PadWetness.WET)
            last = present(await self.client.last_command(robot))
            recorded = present(last.parameters)
            self.assertIs(recorded.suction_level, SuctionLevel.MEDIUM)
            self.assertIs(recorded.pad_plate_wetness, PadWetness.DAMP)
            (mission,) = await self.client.mission_history(
                robot, omit_quickly_cancelled=False
            )
            start = present(mission.command)
            self.assertEqual(start.name, "start")
            self.assertEqual(start.initiator, "manual")
            self.assertEqual(
                start.timestamp, datetime(2020, 1, 1, 12, 16, 21, tzinfo=UTC)
            )
            self.assertIsNone(start.parameters)
            self.assertIsNone(start.favorite_id)
        self.assertTrue(self.messages.empty())

    async def test_schedule_watch_joins_hold_without_replacing_schedule(
        self,
    ) -> None:
        # Named schedule and settings versions advance independently.
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "j710020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"ns": 1, "maps": 3, "sched": 1},
                }
            },
        }
        base = "test/iot/things/downstairs/shadow/name/"
        schedule = base + "rw-schedule"
        settings = base + "rw-settings"
        self.shadow_reports[schedule + "/get"] = {
            "cleanSchedule2": [
                {
                    "type": 0,
                    "enabled": True,
                    "start": {"day": [1], "hour": 8, "min": 15},
                    "cmd": {
                        "command": "start",
                        "pmap_id": "floor",
                        "user_pmapv_id": "edited",
                        "regions": [{"type": "rid", "region_id": "3"}],
                    },
                }
            ]
        }
        self.shadow_reports[settings + "/get"] = {"schedHold": False}
        (robot,) = await self.client.robots(refresh=True)
        self.paths.clear()
        async with (
            asyncio.timeout(8),
            aclosing(
                self.client.watch_schedule(
                    robot, include_hold=True, resolve_names=True
                )
            ) as updates,
        ):
            initial = await anext(updates)
            (entry,) = present(initial.active_entries())
            (room,) = present(entry.command.targets)
            self.assertEqual(room.name, "Kitchen")
            await self.publish_shadow_update(
                {"desired": {"schedHold": True}}, 2, base=settings
            )
            await self.publish_shadow_update(
                {"reported": {"childLock": True}}, 3, base=settings
            )
            await self.publish_shadow_update(
                {"reported": {"schedHold": True}}, 4, base=settings
            )
            held = await anext(updates)
            self.assertIs(held.on_hold, True)
            self.assertEqual(held.active_entries(), ())
            self.assertIs(held.entries, initial.entries)
            self.assertEqual(held.version_for_update(robot), 1)
            self.assertEqual(held.timestamp, initial.timestamp)
            await self.publish_shadow_update(
                {"reported": {"cleanSchedule2": []}}, 2, base=schedule
            )
            cleared = await anext(updates)
            self.assertEqual(cleared.version, 2)
            self.assertEqual(cleared.entries, ())
            self.assertIs(cleared.on_hold, True)
        self.assertCountEqual(
            self.shadow_reads, [schedule + "/get", settings + "/get"]
        )
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])

    async def test_schedule_watch_keeps_pending_start_until_robot_report(
        self,
    ) -> None:
        # Lewis simulator weekday entry, including the disabled flag.
        start = {
            "enabled": False,
            "type": 0,
            "start": {"day": [1, 3, 5], "hour": 9, "min": 0},
            "cmd": {"command": "start"},
        }
        self.reported = {"cleanSchedule2": []}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_schedule(self.first)) as schedules,
        ):
            self.assertFalse((await anext(schedules)).change_pending)
            await self.publish_shadow_update(
                {"desired": {"cleanSchedule2": [start]}}, 2
            )
            await self.publish_shadow_update({"reported": {"batPct": 61}}, 3)
            pending = await anext(schedules)
            self.assertEqual(pending.version, 2)
            self.assertTrue(pending.change_pending)
            self.assertEqual(pending.entries, ())
            unrelated = await anext(schedules)
            self.assertTrue(unrelated.change_pending)
            self.assertEqual(unrelated.entries, ())
            await self.publish_shadow_update(
                {
                    "desired": {"cleanSchedule2": None},
                    "reported": {"cleanSchedule2": [start]},
                },
                4,
            )
            confirmed = await anext(schedules)
            self.assertFalse(confirmed.change_pending)
            (entry,) = present(confirmed.entries)
            self.assertEqual(entry.local_time, time(9))
            self.assertFalse(entry.enabled)
            self.assertEqual(
                entry.days, {Day.MONDAY, Day.WEDNESDAY, Day.FRIDAY}
            )
            self.assertEqual(confirmed.version_for_update(self.first), 4)
            await self.publish_shadow_update(
                {"reported": {"cleanSchedule2": []}}, 5
            )
            removed = await anext(schedules)
            self.assertFalse(removed.change_pending)
            self.assertEqual(removed.entries, ())
            self.assertTrue(self.messages.empty())

    async def test_schedule_watch_resolves_names_only_for_matching_maps(
        self,
    ) -> None:
        def names(schedule: RobotSchedule) -> list[str | None]:
            (entry,) = present(schedule.entries)
            return [area.name for area in entry.command.targets or ()]

        command: dict[str, object] = {
            "command": "start",
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "regions": [
                {"region_id": "3"},
                {"region_id": "3", "type": "zid"},
            ],
        }
        row = {
            "enabled": True,
            "type": 0,
            "start": {"day": [1], "hour": 7, "min": 0},
            "cmd": command,
        }
        self.reported = {"cleanSchedule2": [row]}
        path = "/v1/downstairs/pmaps"
        async with asyncio.timeout(8):
            for watch in (
                self.client.watch_schedule(self.first),
                self.client.watch_schedule(
                    self.first, resolve_names=True, smart_maps=[]
                ),
            ):
                async with aclosing(watch) as stream:
                    self.assertEqual(names(await anext(stream)), [None, None])
            self.assertNotIn(path, self.paths)
            self.reported = {"cleanSchedule2": []}
            empty = await self.client.schedule(self.first, resolve_names=True)
            self.assertEqual(empty.entries, ())
            self.assertNotIn(path, self.paths)
            teammate = {**row, "cmd": {**command, "robot_id": "upstairs"}}
            self.reported = {"cleanSchedule2": [teammate]}
            other = await self.client.schedule(self.first, resolve_names=True)
            self.assertEqual(names(other), [None, None])
            self.assertNotIn(path, self.paths)
            whole = {**row, "cmd": {"command": "start"}}
            self.reported = {"cleanSchedule2": [whole]}
            async with aclosing(
                self.client.watch_schedule(self.first, resolve_names=True)
            ) as stream:
                (entry,) = present((await anext(stream)).entries)
                self.assertIsNone(entry.command.targets)
                self.assertNotIn(path, self.paths)
                await self.publish_shadow_update(
                    {"reported": {"cleanSchedule2": [teammate]}}, 2
                )
                self.assertEqual(names(await anext(stream)), [None, None])
                self.assertNotIn(path, self.paths)
                await self.publish_shadow_update(
                    {"reported": {"cleanSchedule2": [row]}}, 3
                )
                self.assertEqual(
                    names(await anext(stream)), ["Kitchen", "Table"]
                )
                command["user_pmapv_id"] = "other"
                await self.publish_shadow_update(
                    {"reported": {"cleanSchedule2": [row]}}, 4
                )
                self.assertEqual(names(await anext(stream)), [None, None])
            self.assertEqual(self.paths.count(path), 1)
            async with aclosing(
                self.client.watch_schedule(self.second, resolve_names=True)
            ) as stream:
                await anext(stream)
            self.assertNotIn("/v1/upstairs/pmaps", self.paths)

    async def test_locate_and_spot_requests_use_the_selected_robot(self):
        async with asyncio.timeout(8):
            for robot, control, expected in (
                (self.second, Control.FIND, "find"),
                (self.first, Control.SPOT, "spot"),
            ):
                await self.client.send_command(robot, control)
                topic, body = await self.messages.get()
                self.assertEqual(
                    topic, f"test/robots/things/{robot.robot_id}/cmd"
                )
                self.assertEqual(body["command"], expected)
                self.assertEqual(body["initiator"], "rmtApp")
                self.assertIs(type(body["time"]), int)

    async def test_missing_group_does_not_block_http_or_use_another_robots_connection(
        self,
    ):
        await self.client.disconnect()
        self.tokens[0]["devices"] = ["upstairs"]
        await self.client.connect()
        with self.assertRaises(RoombaCloudAuthError):
            await self.client.state(self.first)
        self.assertEqual(self.connections, [])
        self.assertEqual(
            (await self.client.mission_history(self.first))[
                0
            ].cleaning_minutes,
            12,
        )

    async def test_authorization_renewal_and_two_device_groups(self):
        await self.client.disconnect()
        self.tokens[0].update(devices=["upstairs"], expires=1)
        self.tokens.append(
            {
                **self.tokens[0],
                "client_id": "group-two",
                "devices": ["downstairs"],
                "expires": 2147483647,
            }
        )
        await self.client.connect()
        self.tokens[0].update(client_id="renewed", expires=2147483647)
        async with asyncio.timeout(8):
            await self.client.state(self.second)
            await self.client.state(self.first)
        self.assertEqual(self.connections, ["renewed", "group-two"])

    async def test_established_watch_reopens_and_refreshes_after_interruption(
        self,
    ):
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as updates,
        ):
            self.assertEqual((await anext(updates)).battery_percent, 76)
            self.reported = {"batPct": 58}
            self.interruptions[0]()
            self.assertEqual((await anext(updates)).battery_percent, 58)
            self.assertEqual(self.connections, ["group-one", "group-one"])
            self.assertTrue(self.messages.empty())

    async def test_watch_recovers_when_connection_drops_during_gap_read(
        self,
    ) -> None:
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as updates,
        ):
            self.assertEqual((await anext(updates)).battery_percent, 76)
            self.shadow_requested.clear()
            self.drop_next_get = True
            await self.publish_shadow_update({"reported": {"batPct": 67}}, 3)
            pending = asyncio.create_task(anext(updates))
            _ = await self.shadow_requested.wait()
            self.reported = {"batPct": 58}
            self.version = 4
            self.interruptions[0]()
            refreshed = await pending
            self.assertIs(refreshed.source, StateSource.RESUBSCRIBED)
            self.assertEqual(refreshed.version, 4)
            self.assertEqual(refreshed.battery_percent, 58)
            self.assertTrue(self.messages.empty())

    async def test_expired_group_renews_both_watches_on_one_connection(self):
        self.responses["/v1/robots/downstairs/timeline"] = {"events": []}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as states,
            aclosing(self.client.watch_notifications(self.first)) as notices,
        ):
            self.assertEqual((await anext(states)).battery_percent, 76)
            self.assertTrue((await anext(notices)).is_snapshot)
            self.reported = {"batPct": 45}
            self.tokens[0].update(client_id="renewed", expires=2147484000)
            with patch("roombapy_cloud.session.time", return_value=2147483648):
                state, batch = await asyncio.gather(
                    anext(states), anext(notices)
                )
            self.assertEqual(state.battery_percent, 45)
            self.assertTrue(batch.is_snapshot)
            self.assertEqual(self.connections, ["group-one", "renewed"])
            self.assertEqual(self.paths.count("/v2/login"), 2)

    async def test_quiet_stream_refreshes_at_expiry_without_an_update(self):
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as updates,
        ):
            await anext(updates)
            self.reported = {"batPct": 0}
            expiry = self.tokens[0]["expires"]
            self.tokens[0].update(
                iot_token="replacement", expires=expiry + 600
            )
            loop = asyncio.get_running_loop()
            origin = loop.time()

            def clock():
                return expiry - 0.05 + (loop.time() - origin)

            with patch("roombapy_cloud.session.time", clock):
                self.assertEqual((await anext(updates)).battery_percent, 0)
            self.assertEqual(self.paths.count("/v2/login"), 2)
            self.assertEqual(self.connections, ["group-one", "group-one"])

    async def test_inventory_separates_live_routes_from_http_access(
        self,
    ) -> None:
        # Classic requires both MQTT prefixes, even for one subscription.
        await self.client.disconnect()
        self.response_overrides["/v1/discover/endpoints"] = {
            "current_deployment": "app",
            "gigya": {"api_key": "demo", "datacenter_domain": "us1.gigya.com"},
            "deployments": {
                "app": {
                    "httpBase": "https://public.example",
                    "mqtt": "broker.example",
                    "irbtTopics": "test/account",
                    "iotTopics": "test/cloud",
                },
                "commands": {
                    "httpBaseAuth": "https://private.example",
                    "mqtt": "broker.example",
                    "irbtTopics": "test/robots",
                },
                "shadows": {
                    "httpBaseAuth": "https://private.example",
                    "mqtt": "broker.example",
                    "iotTopics": "test/iot",
                    "irbtTopics": "",
                },
            },
        }
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "password": "dummy",
                    "svcDeplId": "commands",
                    "cap": {"tLine": 2},
                },
                "upstairs": {
                    "sku": "m610020",
                    "password": "dummy",
                    "svcDeplId": "shadows",
                    "cap": {"ns": 1},
                },
            },
        }
        async with asyncio.timeout(8):
            await self.client.connect()
            inventory = await self.client.inventory()
            vacuum, mop = inventory.robots
            self.assertEqual(inventory.unrouted, ())
            self.assertEqual(
                [
                    (issue.robot, issue.reason)
                    for issue in inventory.live_route_issues
                ],
                [
                    (vacuum, "Missing shadow topic prefix"),
                    (mop, "Missing robot topic prefix"),
                ],
            )
            self.assertEqual(inventory.without_live_authorization, ())
            (mission,) = await self.client.mission_history(vacuum)
            self.assertEqual(mission.cleaning_minutes, 12)
            self.assertEqual(self.connections, [])
            # Notifications use account MQTT and the robot's HTTP gateway.
            path = "/v1/robots/downstairs/timeline"
            self.response_overrides[path] = {"events": []}
            async with aclosing(
                self.client.watch_notifications(vacuum)
            ) as notices:
                self.assertTrue((await anext(notices)).is_snapshot)
                self.tokens[0].update(client_id="renewed", iot_token="new")
                _ = await self.client.robots(refresh=True)
                self.assertTrue((await anext(notices)).is_snapshot)
            self.assertEqual(self.paths.count(path), 2)
            self.assertEqual(self.connections, ["group-one", "renewed"])

    async def test_inventory_checks_live_expiry_without_connecting(
        self,
    ) -> None:
        self.paths.clear()
        with patch("roombapy_cloud.session.time", return_value=2147483646):
            active = await self.client.inventory()
        with patch("roombapy_cloud.session.time", return_value=2147483647):
            expired = await self.client.inventory()
        self.assertEqual(active.without_live_authorization, ())
        self.assertEqual(
            expired.without_live_authorization, (self.first, self.second)
        )
        self.assertEqual(expired.unrouted, ())
        self.assertEqual(expired.live_route_issues, ())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.connections, [])

    async def test_inventory_distinguishes_filtered_records_and_empty_account(
        self,
    ) -> None:
        response = login_response()
        response["robots"] = {
            "other-app": {
                "sku": "i710020",
                "password": "private",
                "digiCap": {"appVer": 1},
            },
            "no-access": {"sku": "i710020"},
            "unknown": {"sku": "unrecognized", "password": "private"},
        }
        self.response_overrides["/v2/login"] = response
        inventory = await self.client.inventory(refresh=True)
        self.assertFalse(inventory.empty)
        self.assertEqual(inventory.robots, ())
        self.assertCountEqual(
            inventory.omissions,
            [
                RobotOmission.OTHER_APP,
                RobotOmission.MISSING_DEVICE_CREDENTIAL,
                RobotOmission.UNKNOWN_SKU,
            ],
        )
        self.assertNotIn("no-access", repr(inventory))
        self.assertNotIn("private", repr(inventory))
        response["robots"].clear()
        self.assertTrue((await self.client.inventory(refresh=True)).empty)

    async def test_refresh_moves_a_watch_and_ends_a_removed_robots_stream(
        self,
    ) -> None:
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch(self.first)) as kept,
            aclosing(self.client.watch(self.second)) as removed,
        ):
            self.assertEqual((await anext(kept)).battery_percent, 76)
            self.assertEqual((await anext(removed)).battery_percent, 76)
            response = login_response()
            response["robots"] = {
                "downstairs": {
                    "sku": "i710020",
                    "name": "Renamed",
                    "svcDeplId": "demo",
                    "password": "private",
                },
                "replacement": {
                    "sku": "m610020",
                    "svcDeplId": "unavailable",
                    "password": "private",
                },
            }
            response["connection_tokens"] = [
                {
                    "client_id": "renewed",
                    "iot_token": "dummy",
                    "iot_signature": "dummy",
                    "iot_authorizer_name": "demo",
                    "devices": ["downstairs"],
                    "expires": 2147483647,
                }
            ]
            self.response_overrides["/v2/login"] = response
            self.reported = {"batPct": 53}
            robots, inventory = await asyncio.gather(
                self.client.robots(refresh=True),
                self.client.inventory(refresh=True),
            )
            self.assertEqual(self.paths.count("/v2/login"), 2)
            self.assertEqual(robots, inventory.robots)
            renamed, replacement = robots
            self.assertEqual(renamed.name, "Renamed")
            self.assertEqual(inventory.unrouted, (replacement,))
            (issue,) = inventory.live_route_issues
            self.assertIs(issue.robot, replacement)
            self.assertEqual(
                issue.reason, "Robot deployment missing from service discovery"
            )
            (unassigned,) = inventory.without_live_authorization
            self.assertIs(unassigned, inventory.robots[1])
            self.assertTrue(inventory.includes(self.first))
            self.assertFalse(inventory.includes(self.second))
            resumed = await anext(kept)
            self.assertEqual(resumed.battery_percent, 53)
            self.assertIs(resumed.source, StateSource.RESUBSCRIBED)
            self.assertIsNone(await anext(removed, None))
            self.assertEqual(await self.client.robots(), robots)
            self.assertEqual(self.paths.count("/v2/login"), 2)

    async def test_refresh_switches_shadow_layout_without_new_tokens(
        self,
    ) -> None:
        base = "test/iot/things/downstairs/shadow"
        secondary = "test/iot/things/upstairs/shadow"
        current = base + "/name/ro-currentstate"
        settings = base + "/name/rw-settings"
        self.shadow_reports = {
            base + "/get": {"batPct": 76, "name": "Downstairs"},
            secondary + "/get": {"batPct": 74},
            current + "/get": {"batPct": 53},
            settings + "/get": {"name": "Kitchen"},
        }
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": self.tokens,
            "robots": {
                "downstairs": {
                    "sku": "i710020",
                    "svcDeplId": "demo",
                    "password": "dummy",
                    "cap": {"ns": 1},
                },
                "upstairs": {
                    "sku": "R980020",
                    "svcDeplId": "demo",
                    "password": "dummy",
                },
            },
        }
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_all()) as states,
            aclosing(self.client.watch_settings(self.first)) as preferences,
        ):
            initial = [await anext(states), await anext(states)]
            self.assertCountEqual(
                [
                    (item.robot, present(item.state).battery_percent)
                    for item in initial
                ],
                [(self.first, 76), (self.second, 74)],
            )
            self.assertEqual((await anext(preferences)).name, "Downstairs")
            refreshed, _ = await self.client.robots(refresh=True)
            self.assertTrue(refreshed.capabilities.supports_named_shadows)
            update = await anext(states)
            self.assertIs(update.robot, refreshed)
            state = present(update.state)
            self.assertIs(state.source, StateSource.RESUBSCRIBED)
            self.assertEqual(state.battery_percent, 53)
            self.assertEqual((await anext(preferences)).name, "Kitchen")
            await self.publish_shadow_update(
                {"reported": {"batPct": 0}}, 2, base=current
            )
            self.assertEqual(
                present((await anext(states)).state).battery_percent, 0
            )
            await self.publish_shadow_update(
                {"reported": {"batPct": 73}}, 2, base=secondary
            )
            other = await anext(states)
            self.assertEqual(other.robot.robot_id, "upstairs")
            self.assertIs(present(other.state).source, StateSource.PATCH)
            self.assertEqual(present(other.state).battery_percent, 73)
            self.assertEqual(
                (await self.client.state(self.first)).battery_percent, 53
            )
            self.assertEqual(
                (await self.client.settings(self.first)).name, "Kitchen"
            )
            assert_type(await self.client.set_name(self.first, "Étoile"), None)
            self.assertEqual(
                await self.messages.get(),
                (
                    settings + "/update",
                    {"state": {"desired": {"name": "Étoile"}}},
                ),
            )
        self.assertCountEqual(
            self.shadow_reads,
            [
                base + "/get",
                base + "/get",
                secondary + "/get",
                current + "/get",
                settings + "/get",
                current + "/get",
                settings + "/get",
            ],
        )
        self.assertEqual(self.paths.count("/v2/login"), 2)
        self.assertEqual(self.connections, ["group-one"])

    async def test_renewal_moves_live_watch_when_robot_changes_group(self):
        async with (
            asyncio.timeout(5),
            aclosing(self.client.watch(self.first)) as updates,
        ):
            await anext(updates)
            waiting = asyncio.create_task(anext(updates))
            self.tokens[0]["devices"] = ["upstairs"]
            self.tokens.append(
                {
                    **self.tokens[0],
                    "client_id": "new-group",
                    "devices": ["downstairs"],
                }
            )
            self.reject_history = True
            with self.assertRaises(RoombaCloudAuthError):
                await self.client.mission_history(self.first)
            self.reported = {"batPct": 19}
            await self.client.robots()
            self.assertEqual((await waiting).battery_percent, 19)
            self.assertEqual(self.connections, ["group-one", "new-group"])
            self.assertEqual(
                self.paths.count("/v1/downstairs/missionhistory"), 1
            )

    async def test_broker_loss_ends_watch_with_connection_error(self):
        async with asyncio.timeout(8):
            updates = self.client.watch(self.first)
            self.assertEqual((await anext(updates)).battery_percent, 76)
            await self.stop_broker()
            with self.assertRaises(RoombaCloudConnectionError):
                await anext(updates)

    async def test_voice_selection_uses_freshly_reported_options(self):
        self.reported = {
            "langs2": {
                "dLangs": {"langs": ["en-US_1", "en-US_2"]},
                "sLang": "en-US_1",
            }
        }
        async with asyncio.timeout(8):
            settings = await self.client.settings(self.second)
            self.assertEqual(settings.voice, RobotVoice("en-US", "1"))
            choice = present(settings.available_voices)[1]
            await self.client.set_voice(self.second, choice)
            self.assertEqual(
                await self.messages.get(),
                (
                    "test/iot/things/upstairs/shadow/update",
                    {"state": {"desired": {"langs2": {"sLang": "en-US_2"}}}},
                ),
            )
            self.reported = {"langs2": {"dLangs": {"langs": ["en-US_1"]}}}
            with self.assertRaises(ValueError):
                await self.client.set_voice(self.second, choice)

    async def test_concurrent_reads_share_one_group_connection(self):
        async with asyncio.timeout(8):
            results = await asyncio.gather(
                self.client.state(self.first), self.client.state(self.second)
            )
        self.assertEqual(
            [state.robot_id for state in results], ["downstairs", "upstairs"]
        )
        self.assertEqual(self.connections, ["group-one"])

    async def test_rename_waits_for_reported_state_before_reflecting_change(
        self,
    ):
        self.reported = {"name": "Original"}
        async with asyncio.timeout(8):
            updates = self.client.watch_settings(self.first)
            self.addAsyncCleanup(updates.aclose)
            self.assertEqual((await anext(updates)).name, "Original")
            await self.client.set_name(self.first, "Étoile")
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(body, {"state": {"desired": {"name": "Étoile"}}})
            self.assertEqual(
                (await self.client.settings(self.first)).name, "Original"
            )
            update = {
                "version": 2,
                "timestamp": 1700000001,
                "state": {"reported": {"name": "Étoile"}},
            }
            sent, _ = self.server.publish(
                topic + "/accepted", json.dumps(update), QOS
            )
            await asyncio.wrap_future(sent)
            self.assertEqual((await anext(updates)).name, "Étoile")
            self.assertEqual(self.first.name, "Downstairs")

    async def test_readiness_toggle_preserves_unreported_lead_time(self):
        self.reported = {"precheck": {"readiness": 1}}
        async with asyncio.timeout(8):
            await self.client.set_readiness_precheck(self.first, enabled=False)
            self.assertEqual(
                await self.messages.get(),
                (
                    "test/iot/things/downstairs/shadow/update",
                    {"state": {"desired": {"precheck": {"readiness": 0}}}},
                ),
            )

    async def test_avoidance_setting_is_confirmed_only_by_a_report(self):
        self.reported = {"odoaMode": 1}
        async with asyncio.timeout(8):
            settings = await self.client.settings(self.first)
            self.assertIs(settings.obstacle_avoidance, ObstacleAvoidance.OFF)
            await self.client.set_preferences(
                self.first,
                obstacle_avoidance=ObstacleAvoidance.AUTOMATIC,
                passes=CleaningPasses.SINGLE,
            )
            topic, payload = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(
                payload,
                {
                    "state": {
                        "desired": {
                            "odoaMode": 0,
                            "twoPass": False,
                            "noAutoPasses": True,
                        }
                    }
                },
            )
            self.assertIs(
                (await self.client.settings(self.first)).obstacle_avoidance,
                ObstacleAvoidance.OFF,
            )

    def observe_publish_ack(self) -> asyncio.Event:
        """Wait for publisher acknowledgement, not the subscriber's echo."""
        acknowledged = asyncio.Event()
        publish = Broker.publish

        async def observed(
            broker: Broker,
            topic: str,
            payload: bytes,
            /,
            *,
            qos: int,
            retain: bool,
        ) -> None:
            await publish(broker, topic, payload, qos=qos, retain=retain)
            acknowledged.set()

        self.enterContext(patch.object(Broker, "publish", observed))
        return acknowledged

    async def renew_with_named_shadows(self) -> None:
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "connection_tokens": [
                {
                    **self.tokens[0],
                    "client_id": "renewed",
                    "iot_token": "new",
                }
            ],
            "robots": {
                "downstairs": {
                    "sku": "i515020",
                    "password": "dummy",
                    "svcDeplId": "demo",
                    "cap": {"addOnHw": 3, "ns": 1},
                }
            },
        }
        _ = await self.client.robots(refresh=True)

    async def test_prepared_start_survives_state_route_change_without_replay(
        self,
    ) -> None:
        # Classic double-pass command with a constructed renewal during a run.
        shared = "test/iot/things/downstairs/shadow/get"
        named = "test/iot/things/downstairs/shadow/name/ro-currentstate/get"
        self.reported = {"cleanMissionStatus": MISSION_STATUS}
        cleaning = Cleaning.for_home(
            self.first,
            preferences=CleaningPreferences(passes=CleaningPasses.DOUBLE),
        )
        prepared = await self.client.prepare_selection(self.first, cleaning)
        acknowledged = self.observe_publish_ack()
        async with asyncio.timeout(8):
            pending = asyncio.create_task(
                self.client.execute_selection(self.first, prepared, wait=5)
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "start")
            self.assertEqual(
                body["params"], {"twoPass": True, "noAutoPasses": True}
            )
            self.assertEqual(self.shadow_reads, [shared])
            self.shadow_reports[named] = {
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "run",
                    "nMssn": 823,
                }
            }
            await acknowledged.wait()
            await self.renew_with_named_shadows()
            result = await pending
            assert_type(result, CurrentState | None)
            confirmed = present(result)
            self.assertIs(confirmed.source, StateSource.RESUBSCRIBED)
            self.assertEqual(present(confirmed.mission).number, 823)
            self.assertEqual(self.shadow_reads, [shared, named])
            self.assertTrue(self.messages.empty())

            self.shadow_reports[named] = {
                "dock": {"known": True, "state": 301}
            }
            _ = await self.client.send_dock_command(
                self.first, DockControl.EVACUATE
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "evac")
        self.assertEqual(self.shadow_reads, [shared, named, named])
        self.assertEqual(self.connections, ["group-one", "renewed"])
        self.assertTrue(self.messages.empty())

    async def test_start_wait_ignores_stale_echo_and_confirms_run(self):
        idle = {
            **MISSION_STATUS,
            "cycle": "none",
            "phase": "stop",
            "notReady": 0,
        }
        running = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "run",
            "notReady": 0,
        }
        self.reported = {"cleanMissionStatus": idle}
        async with asyncio.timeout(8):
            task = asyncio.create_task(self.client.start(self.first, wait=5))
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "start")
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": running}}, 1
            )
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": idle}}, 2
            )
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": running}}, 3
            )
            state = present(await task)
        self.assertEqual(state.version, 3)
        self.assertTrue(present(state.mission).running)

    async def test_pause_resume_and_return_wait_for_reported_changes(self):
        running = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "run",
            "notReady": 0,
        }
        paused = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "stop",
            "notReady": 0,
        }
        returning = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "hmUsrDock",
            "notReady": 0,
        }
        self.reported = {"cleanMissionStatus": running}
        async with asyncio.timeout(8):
            task = asyncio.create_task(self.client.pause(self.first, wait=5))
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "pause")
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": paused}}, 2
            )
            paused_state = present(await task)

            self.assertTrue(present(paused_state.mission).paused)
            self.version = 2
            self.reported = {"cleanMissionStatus": paused}
            task = asyncio.create_task(self.client.resume(self.first, wait=5))
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "resume")
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": running}}, 3
            )
            running_state = present(await task)

            self.assertEqual(running_state.version, 3)
            self.assertTrue(present(running_state.mission).running)
            self.version = 3
            self.reported = {"cleanMissionStatus": running}
            task = asyncio.create_task(self.client.dock(self.first, wait=5))
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "dock")
            await self.publish_shadow_update(
                {"reported": {"cleanMissionStatus": returning}}, 4
            )
            returning_state = present(await task)

        self.assertEqual(returning_state.version, 4)
        self.assertTrue(present(returning_state.mission).returning)

    async def test_dock_action_wait_confirms_reported_function_state(self):
        dock = {
            "known": True,
            "cap": {"evac": 1, "fr": 1},
            "state": 301,
            "frState": 401,
        }
        self.reported = {"dock": dock}
        async with asyncio.timeout(8):
            task = asyncio.create_task(
                self.client.send_dock_command(
                    self.first, DockControl.EVACUATE, wait=5
                )
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "evac")
            await self.publish_shadow_update(
                {"reported": {"dock": {"state": 302}}}, 2
            )
            evacuating = present(await task)

            self.assertEqual(evacuating.version, 2)
            self.assertIs(present(evacuating.dock).state, DockState.EVACUATING)
            self.assertEqual(len(self.shadow_reads), 1)

            self.version = 2
            self.reported = {"dock": {**dock, "state": 302}}
            task = asyncio.create_task(
                self.client.send_dock_command(
                    self.first, DockControl.REFILL, wait=5
                )
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "flrefill")
            await self.publish_shadow_update(
                {"reported": {"dock": {"frState": 403}}}, 3
            )
            refilling = present(await task)

        self.assertEqual(refilling.version, 3)
        self.assertIs(
            present(refilling.dock).refill_state, DockState.REFILLING
        )
        self.assertEqual(len(self.shadow_reads), 2)

    async def test_startup_pass_flag_waits_for_the_automatic_setting(
        self,
    ) -> None:
        # Stingray startup followed by the simulator's complete setting.
        self.reported = {"ecoCharge": False, "twoPass": False}
        async with (
            asyncio.timeout(8),
            aclosing(self.client.watch_settings(self.first)) as updates,
        ):
            startup = await anext(updates)
            self.assertIs(startup.eco_charge, False)
            self.assertIs(startup.two_pass, False)
            self.assertIsNone(startup.passes)
            await self.publish_shadow_update(
                {"reported": {"noAutoPasses": False}}, 2
            )
            self.assertIs((await anext(updates)).passes, CleaningPasses.AUTO)
            await self.publish_shadow_update(
                {"reported": {"noAutoPasses": True}}, 3
            )
            self.assertIs((await anext(updates)).passes, CleaningPasses.SINGLE)
        self.assertEqual(len(self.shadow_reads), 1)

    async def test_atlantis_navigation_strategy_uses_integer_settings(
        self,
    ) -> None:
        self.response_overrides["/v2/login"] = {
            **login_response(),
            "robots": {
                "downstairs": {
                    "sku": "R111840",
                    "password": "dummy",
                    "cap": {
                        "carpetBoost": 2,
                        "eCmd": 1,
                        "lang": 0,
                        "ota": 1,
                        "svcConf": 1,
                    },
                }
            },
            "connection_tokens": self.tokens,
        }
        self.reported = {"navStrategy": 1}
        async with asyncio.timeout(8):
            (robot,) = await self.client.robots(refresh=True)
            settings = await self.client.settings(robot)
            self.assertIs(
                settings.navigation_strategy, NavigationStrategy.SYSTEMATIC
            )
            task = asyncio.create_task(
                self.client.set_preferences(
                    robot,
                    navigation_strategy=NavigationStrategy.RANDOM,
                    wait=5,
                )
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(body, {"state": {"desired": {"navStrategy": 0}}})
            await self.publish_shadow_update(
                {"reported": {"navStrategy": 0}}, 2
            )
            self.assertIs(
                present(await task).navigation_strategy,
                NavigationStrategy.RANDOM,
            )

    async def test_preference_wait_confirms_matching_reported_value(self):
        self.reported = {
            "odoaMode": 1,
            "twoPass": False,
            "noAutoPasses": False,
        }
        async with asyncio.timeout(8):
            task = asyncio.create_task(
                self.client.set_preferences(
                    self.first,
                    wait=5,
                    obstacle_avoidance=ObstacleAvoidance.AUTOMATIC,
                    passes=CleaningPasses.SINGLE,
                )
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(
                body,
                {
                    "state": {
                        "desired": {
                            "odoaMode": 0,
                            "twoPass": False,
                            "noAutoPasses": True,
                        }
                    }
                },
            )
            await self.publish_shadow_update(
                {
                    "desired": {
                        "odoaMode": 0,
                        "twoPass": False,
                        "noAutoPasses": True,
                    }
                },
                2,
            )
            await self.publish_shadow_update(
                {
                    "reported": {
                        "odoaMode": 1,
                        "twoPass": False,
                        "noAutoPasses": False,
                    }
                },
                3,
            )
            await self.publish_shadow_update(
                {
                    "reported": {
                        "odoaMode": 0,
                        "twoPass": False,
                        "noAutoPasses": True,
                    }
                },
                4,
            )
            settings = present(await task)
        self.assertEqual(settings.version, 4)
        self.assertIs(settings.obstacle_avoidance, ObstacleAvoidance.AUTOMATIC)
        self.assertIs(settings.passes, CleaningPasses.SINGLE)

    async def test_bin_detection_confirmation_survives_new_settings_route(
        self,
    ) -> None:
        # Classic bin detection codes with a constructed login renewal.
        shared = "test/iot/things/downstairs/shadow"
        named = shared + "/name/rw-settings"
        self.reported = {"binTypeDetect": 0}
        acknowledged = self.observe_publish_ack()
        async with asyncio.timeout(8):
            pending = asyncio.create_task(
                self.client.set_bin_detection(
                    self.first, BinDetection.COMBO_BIN_MANUAL, wait=5
                )
            )
            self.assertEqual(
                await self.messages.get(),
                (
                    shared + "/update",
                    {"state": {"desired": {"binTypeDetect": 1}}},
                ),
            )
            self.shadow_reports[named + "/get"] = {"binTypeDetect": 1}
            await acknowledged.wait()
            await self.renew_with_named_shadows()
            confirmed = present(await pending)
            self.assertIs(
                confirmed.bin_detection, BinDetection.COMBO_BIN_MANUAL
            )
            self.assertEqual(
                self.shadow_reads, [shared + "/get", named + "/get"]
            )

            _ = await self.client.set_bin_detection(
                self.first, BinDetection.COMBO_BIN_AUTOMATIC
            )
            self.assertEqual(
                await self.messages.get(),
                (
                    named + "/update",
                    {"state": {"desired": {"binTypeDetect": 2}}},
                ),
            )
        self.assertEqual(
            self.shadow_reads,
            [shared + "/get", named + "/get", named + "/get"],
        )
        self.assertEqual(self.connections, ["group-one", "renewed"])
        self.assertTrue(self.messages.empty())

    async def test_settings_wait_reuses_subscription_snapshot(self):
        self.reported = {"childLock": False}
        async with asyncio.timeout(8):
            task = asyncio.create_task(
                self.client.set_child_lock(self.first, enabled=True, wait=5)
            )
            topic, body = await self.messages.get()
            self.assertEqual(topic, "test/iot/things/downstairs/shadow/update")
            self.assertEqual(body, {"state": {"desired": {"childLock": True}}})
            await self.publish_shadow_update(
                {"reported": {"childLock": True}}, 2
            )
            result = await task
            assert_type(result, RobotSettings | None)
            settings = present(result)
        self.assertEqual(settings.version, 2)
        self.assertIs(settings.child_lock, True)
        self.assertEqual(len(self.shadow_reads), 1)

    async def test_selection_issues_reads_current_maps_once(self):
        (floor,) = await self.client.smart_maps(self.first)
        prepared = await self.client.prepare_selection(
            self.first,
            Cleaning.for_areas(self.first, [floor.room("Kitchen")]),
        )
        self.paths.clear()
        self.assertEqual(
            await self.client.selection_issues(self.first, prepared), ()
        )
        self.assertEqual(self.paths, ["/v1/downstairs/pmaps"])
        cast("list[MapRecord]", self.responses["/v1/downstairs/pmaps"])[0][
            "active_pmapv_id"
        ] = "new"
        issues = await self.client.selection_issues(self.first, prepared)
        self.assertEqual(
            [issue.kind for issue in issues],
            [SelectionIssueKind.REVISION_CHANGED],
        )
        self.assertEqual(self.paths.count("/v1/downstairs/pmaps"), 2)
        self.assertTrue(self.messages.empty())

    async def test_stale_selection_is_reported_before_publishing(self):
        (floor,) = await self.client.smart_maps(self.first)
        prepared = await self.client.prepare_selection(
            self.first,
            Cleaning.for_areas(self.first, [floor.room("Kitchen")]),
        )
        cast("list[MapRecord]", self.responses["/v1/downstairs/pmaps"])[0][
            "active_pmapv_id"
        ] = "new"
        try:
            await self.client.execute_selection(self.first, prepared)
        except StaleSelectionError as error:
            issues = error.issues
        else:
            self.fail("Expected stale selection rejection")
        self.assertEqual(
            [issue.kind for issue in issues],
            [SelectionIssueKind.REVISION_CHANGED],
        )
        self.assertEqual(self.connections, [])
        self.assertTrue(self.messages.empty())

    async def test_command_wait_timeout_sends_only_once(self):
        running = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "run",
            "notReady": 0,
        }
        self.reported = {"cleanMissionStatus": running}
        async with asyncio.timeout(8):
            result = await self.client.pause(self.first, wait=0.4)
            self.assertIsNone(result)
            topic, body = self.messages.get_nowait()
            self.assertEqual(topic, "test/robots/things/downstairs/cmd")
            self.assertEqual(body["command"], "pause")
            await asyncio.sleep(0.05)
            self.assertTrue(self.messages.empty())
