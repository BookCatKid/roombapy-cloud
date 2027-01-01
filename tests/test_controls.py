"""Constructed controls from Android mission and region serializers."""

import asyncio
import json
import unittest
from calendar import Day
from dataclasses import replace
from datetime import UTC, time
from typing import TYPE_CHECKING, Unpack, cast, override
from unittest.mock import patch

from roombapy_cloud import (
    CleaningPasses,
    CleaningPreferences,
    Control,
    DockControl,
    OperatingMode,
    PadWetness,
    ScheduledAreas,
    ScheduledCleaning,
    VacuumPower,
)
from roombapy_cloud.account import (
    AccountRobot,
    CapabilityFields,
    read_inventory,
)
from roombapy_cloud.commands import (
    AreaTarget,
    AreaType,
    CommandPayload,
    CommandRegion,
)
from roombapy_cloud.controls import ControlClient
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.maps import MapRecord, parse_smart_maps
from roombapy_cloud.shadows import parse_current_state, parse_schedule
from tests.assertions import present
from tests.publisher import PublisherMock

if TYPE_CHECKING:
    from roombapy_cloud.docks import DockFields


def account_robot(
    robot_id: str, *, sku: str = "i710020", **cap: Unpack[CapabilityFields]
) -> AccountRobot:
    (robot,) = read_inventory(
        {"robots": {robot_id: {"sku": sku, "password": "dummy", "cap": cap}}}
    ).robots
    return robot


class MissionControls(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.unit: AccountRobot
        self.other: AccountRobot
        self.publisher: PublisherMock
        self.client: ControlClient

    @override
    def setUp(self) -> None:
        self.unit = account_robot("unit", maps=3, pmaps=5)
        self.other = account_robot("other", maps=3, pmaps=5)
        self.publisher = PublisherMock()
        self.client = ControlClient(
            self.publisher, robot_topic_prefix="region/robot"
        )

    async def test_android_commands_and_sapphire_command_topic(self):
        for control, command in (
            (Control.FIND, "find"),
            (Control.SPOT, "spot"),
            (Control.START, "start"),
            (Control.PAUSE, "pause"),
            (Control.RESUME, "resume"),
            (Control.STOP, "stop"),
            (Control.DOCK, "dock"),
        ):
            with (
                self.subTest(control=control),
                patch(
                    "roombapy_cloud.controls.time", return_value=1700000000.9
                ),
            ):
                await self.client.send("unit", control)
                args, kwargs = self.publisher.last
                topic, payload = args
                self.assertEqual(topic, "region/robot/things/unit/cmd")
                self.assertEqual(kwargs, {"qos": 1, "retain": False})
                self.assertEqual(
                    json.loads(payload),
                    {
                        "command": command,
                        "time": 1700000000,
                        "initiator": "rmtApp",
                    },
                )

    async def test_single_favorite_uses_current_map_and_fresh_start_metadata(
        self,
    ):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "user_pmapv_id": "edit",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Zone"}],
                    },
                }
            ],
            robot_id="unit",
        )
        areas: list[CommandRegion] = [
            {"region_id": "3", "type": "zid"},
            {
                "region_id": "3",
                "type": "rid",
                "params": {"noAutoPasses": True, "twoPass": False},
            },
        ]
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "morning",
                    "commanddefs": [
                        {
                            "robot_id": "unit",
                            "id": "1",
                            "command": "start",
                            "select_all": False,
                            "ordered": 1,
                            "pmap_id": "floor",
                            "user_pmapv_id": "edit",
                            "regions": areas,
                        }
                    ],
                }
            ]
        )
        robot = account_robot("unit", maps=3, pmaps=5, multiPass=2)
        for maps in (
            [],
            [replace(floor, user_map_version_id="new")],
            [replace(floor, zones={})],
        ):
            with self.assertRaises(ValueError):
                await self.client.start_favorite(
                    robot, favorite, smart_maps=maps
                )
        self.publisher.publish.assert_not_awaited()
        with patch("roombapy_cloud.controls.time", return_value=123):
            await self.client.start_favorite(
                robot, favorite, smart_maps=iter([floor])
            )
        self.publisher.publish.assert_awaited_once()
        (topic, payload), options = self.publisher.last
        self.assertEqual(topic, "region/robot/things/unit/cmd")
        self.assertEqual(options, {"qos": 1, "retain": False})
        self.assertEqual(
            json.loads(payload),
            {
                "command": "start",
                "favorite_id": "morning",
                "regions": areas,
                "pmap_id": "floor",
                "user_pmapv_id": "edit",
                "ordered": 1,
                "time": 123,
                "initiator": "rmtApp",
            },
        )

    async def test_favorite_id_is_gated_by_map_support_and_ack_is_not_retried(
        self,
    ):
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "morning",
                    "commanddefs": [
                        {
                            "robot_id": "unit",
                            "id": "1",
                            "command": "start",
                            "select_all": True,
                            "pmap_id": "old",
                        }
                    ],
                }
            ]
        )
        self.publisher.publish.side_effect = ConnectionError(
            "lost acknowledgment"
        )
        with self.assertRaises(ConnectionError):
            await self.client.start_favorite(
                account_robot("unit", maps=0), favorite
            )
        self.publisher.publish.assert_awaited_once()
        body = self.publisher.last_command
        self.assertEqual(set(body), {"command", "time", "initiator"})

    async def test_unusable_favorite_never_becomes_whole_home_cleaning(self):
        base: CommandPayload = {
            "robot_id": "unit",
            "command": "start",
            "select_all": True,
        }
        for changes in (
            {"command": "dock"},
            {"time": 12},
            {"robot_id": "other"},
            {"select_all": False},
            {"points": [1]},
            {"params": {"unknown": 1}},
            {"params": {"twoPass": True}},
            {"regions": [{"type": "rid", "region_id": "1"}]},
        ):
            (favorite,) = parse_favorites(
                [
                    {
                        "favorite_id": "morning",
                        "commanddefs": [
                            cast(
                                "CommandPayload",
                                cast("object", {**base, **changes}),
                            )
                        ],
                    }
                ]
            )
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                await self.client.start_favorite(self.unit, favorite)
        (favorite,) = parse_favorites(
            [{"favorite_id": "morning", "commanddefs": [base]}]
        )
        for unsupported in (
            replace(favorite, smart_clean=True),
            replace(favorite, cloud_capable=False),
            replace(favorite, commands=favorite.commands * 2),
        ):
            with self.assertRaises(ValueError):
                await self.client.start_favorite(self.unit, unsupported)
        self.publisher.publish.assert_not_awaited()

    async def test_rejects_invalid_destinations(self):
        for robot_id in ("", "a/b", "+", "#", "a\0"):
            with self.assertRaises(ValueError):
                await self.client.send(robot_id, Control.START)
        self.assertRaises(
            ValueError, ControlClient, self.publisher, robot_topic_prefix=""
        )
        self.publisher.publish.assert_not_called()

    async def test_lost_acknowledgment_is_not_retried(self):
        self.publisher.publish.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            await self.client.send("unit", Control.DOCK)
        self.publisher.publish.assert_awaited_once()

    async def test_cancellation_while_waiting_for_broker(self):
        publishing = asyncio.Event()

        async def pending(*_args: object, **_kwargs: object) -> None:
            publishing.set()
            await asyncio.Future()

        self.publisher.publish.side_effect = pending
        task = asyncio.create_task(self.client.send("unit", Control.STOP))
        await publishing.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.publisher.publish.assert_awaited_once()

    async def test_clean_rooms_uses_active_version_and_integer_ordering(self):
        # Android AssetRegionControlCommandValue carries a vector of UMF rooms.
        (smart_map,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "revision",
                    "robot_ids": ["unit", "other"],
                    "active_pmapv_details": {
                        "regions": [
                            {"id": "1", "name": "A"},
                            {"id": "2", "name": "B"},
                        ],
                        "zones": [{"id": "2", "name": "C"}],
                    },
                }
            ]
        )
        for ordered, flag in ((True, 1), (False, 0)):
            with patch(
                "roombapy_cloud.controls.time", return_value=1700000001
            ):
                await self.client.clean_rooms(
                    self.other, smart_map, ["2", "1"], ordered=ordered
                )
            args, kwargs = self.publisher.last
            self.assertEqual(args[0], "region/robot/things/other/cmd")
            self.assertEqual(kwargs, {"qos": 1, "retain": False})
            body = self.publisher.last_command
            assert "ordered" in body
            self.assertIs(type(body["ordered"]), int)
            self.assertEqual(
                body,
                {
                    "command": "clean",
                    "time": 1700000001,
                    "initiator": "rmtApp",
                    "pmap_id": "floor",
                    "pmapv_id": "revision",
                    "ordered": flag,
                    "regions": [{"region_id": "2"}, {"region_id": "1"}],
                },
            )

    async def test_rejects_empty_foreign_or_zone_only_room_requests(self):
        (smart_map,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "revision",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "A"}],
                        "zones": [{"id": "2", "name": "B"}],
                    },
                }
            ],
            robot_id="unit",
        )
        for robot, rooms in (
            (self.other, ["1"]),
            (self.unit, []),
            (self.unit, ["1", "2"]),
            (self.unit, cast("list[str]", cast("object", "1"))),
        ):
            with self.assertRaises(ValueError):
                await self.client.clean_rooms(
                    robot, smart_map, rooms, ordered=False
                )
        self.publisher.publish.assert_not_called()
        await self.client.clean_rooms(
            self.unit, smart_map, ("1",), ordered=False
        )
        self.publisher.publish.assert_awaited_once()

    async def test_invalid_map_data_cannot_be_sent_as_room_selection(self):
        # San Marino cleantrack parses base-ten IDs and rejects negative rooms.
        for version, room_id in (("", "1"), ("v", "-1"), ("v", "1a")):
            (smart_map,) = parse_smart_maps(
                [
                    {
                        "pmap_id": "map",
                        "active_pmapv_id": version,
                        "active_pmapv_details": {
                            "regions": [{"id": room_id, "name": "A"}]
                        },
                    }
                ],
                robot_id="unit",
            )
            with self.assertRaises(ValueError):
                await self.client.clean_rooms(
                    self.unit, smart_map, [room_id], ordered=True
                )
        self.publisher.publish.assert_not_called()

    async def test_typed_areas_keep_distinct_ids_and_user_version(self):
        # Constructed collision across all three namespaces on one map.
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "user",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                        "keepoutzones": [{"id": "3", "name": "Cable"}],
                    },
                }
            ],
            robot_id="unit",
        )
        targets = (
            AreaTarget("3", AreaType.ZONE),
            AreaTarget("3", AreaType.ROOM),
        )
        with patch("roombapy_cloud.controls.time", return_value=1700000000.9):
            await self.client.clean_areas(
                self.unit, floor, targets, ordered=True
            )
        args, kwargs = self.publisher.last
        self.assertEqual(args[0], "region/robot/things/unit/cmd")
        self.assertEqual(kwargs, {"qos": 1, "retain": False})
        payload = self.publisher.last_command
        assert "ordered" in payload
        self.assertIs(type(payload["ordered"]), int)
        self.assertEqual(
            payload,
            {
                "command": "start",
                "time": 1700000000,
                "initiator": "rmtApp",
                "pmap_id": "floor",
                "user_pmapv_id": "user",
                "ordered": 1,
                "regions": [
                    {"region_id": "3", "type": "zid"},
                    {"region_id": "3", "type": "rid"},
                ],
            },
        )

    async def test_no_area_publish_for_wrong_scope_or_unknown_targets(self):
        data: MapRecord = {
            "pmap_id": "map",
            "active_pmapv_id": "v",
            "active_pmapv_details": {
                "regions": [{"id": "1", "name": "Room"}],
                "zones": [{"id": "2", "name": "Desk"}],
                "observed_zones": [
                    {
                        "id": "4",
                        "extent_type": "rug",
                        "quality": {"confidence": 1},
                    }
                ],
                "keepoutzones": [{"id": "3", "name": "Cable"}],
            },
        }
        missing, floor = parse_smart_maps(
            [data, {**data, "user_pmapv_id": "u"}], robot_id="unit"
        )
        zone = AreaTarget("2", AreaType.ZONE)
        for robot, selected, targets in (
            (self.unit, missing, [zone]),
            (self.other, floor, [zone]),
            (self.unit, floor, []),
            (self.unit, floor, [zone, AreaTarget("1", AreaType.ZONE)]),
            (self.unit, floor, [AreaTarget("3", AreaType.ZONE)]),
            (self.unit, floor, [AreaTarget("4", AreaType.ZONE)]),
            (self.unit, floor, [AreaTarget("2", AreaType.ROOM)]),
            (self.unit, floor, [AreaTarget("1", None)]),
        ):
            with self.assertRaises(ValueError):
                await self.client.clean_areas(
                    robot, selected, targets, ordered=False
                )
        self.publisher.publish.assert_not_called()
        await self.client.clean_areas(self.unit, floor, [zone], ordered=False)
        payload = self.publisher.last_command
        assert "ordered" in payload and "regions" in payload
        self.assertEqual(payload["ordered"], 0)
        self.assertEqual(
            payload["regions"], [{"region_id": "2", "type": "zid"}]
        )

    async def test_map_profile_gates_before_publish(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "map",
                    "active_pmapv_id": "v",
                    "user_pmapv_id": "u",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "Room"}],
                        "zones": [{"id": "1", "name": "Desk"}],
                    },
                }
            ],
            robot_id="unit",
        )
        zone = AreaTarget("1", AreaType.ZONE)
        caps: tuple[CapabilityFields, ...] = (
            {"maps": 3, "pmaps": 6},
            {"maps": 3},
            {"maps": 2, "pmaps": 5},
        )
        for cap in caps:
            with self.assertRaises(ValueError):
                await self.client.clean_areas(
                    account_robot("unit", **cap), floor, [zone], ordered=False
                )
        unordered = account_robot("unit", maps=3, pmaps=2)
        with self.assertRaises(ValueError):
            await self.client.clean_rooms(
                unordered, floor, ["1"], ordered=True
            )
        self.publisher.publish.assert_not_called()
        await self.client.clean_rooms(unordered, floor, ["1"], ordered=False)
        self.publisher.publish.assert_awaited_once()

    async def test_mapping_run_rejects_mismatched_or_incomplete_maps(self):
        for owner, revision, enable in (
            ("other", "active", False),
            ("unit", "", False),
            ("unit", "active", True),
        ):
            (floor,) = parse_smart_maps(
                [{"pmap_id": "floor", "active_pmapv_id": revision}],
                robot_id=owner,
            )
            with self.assertRaises(ValueError):
                await self.client.start_mapping_run(
                    self.unit, smart_map=floor, enable_map_learning=enable
                )
        self.publisher.publish.assert_not_called()

    async def test_extra_run_requires_complete_adjusted_learning(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "active_pmapv_details": {
                        "map_header": {"learning_percentage": 72}
                    },
                }
            ],
            robot_id="unit",
        )
        for clean in (False, True):
            with self.assertRaisesRegex(ValueError, "100%"):
                await self.client.start_mapping_run(
                    self.unit,
                    smart_map=floor,
                    enable_map_learning=False,
                    clean=clean,
                )
        self.publisher.publish.assert_not_called()
        await self.client.start_mapping_run(
            self.unit,
            smart_map=replace(floor, name="Hall"),
            enable_map_learning=False,
            clean=True,
        )
        self.publisher.publish.assert_awaited_once()

    async def test_extra_cleaning_excludes_mop_families(self):
        (floor,) = parse_smart_maps(
            [{"pmap_id": "floor", "active_pmapv_id": "active"}],
            robot_id="unit",
        )
        for sku in ("B240", "M6", "R100", "C710", "Y010"):
            robot = account_robot("unit", sku=sku, maps=3, pmaps=5)
            self.assertTrue(robot.supports_mopping)
            with self.assertRaisesRegex(ValueError, "mop"):
                await self.client.start_mapping_run(
                    robot,
                    smart_map=floor,
                    enable_map_learning=False,
                    clean=True,
                )
        self.publisher.publish.assert_not_called()
        await self.client.start_mapping_run(
            account_robot("unit", sku="M6", maps=3, pmaps=5),
            smart_map=floor,
            enable_map_learning=False,
        )
        self.publisher.publish.assert_awaited_once()

    async def test_failed_learning_update_prevents_mapping_command(self):
        self.publisher.publish.side_effect = ConnectionError("offline")
        with self.assertRaises(ConnectionError):
            await self.client.start_mapping_run(
                self.unit, enable_map_learning=True
            )
        self.publisher.publish.assert_awaited_once()
        topic, body = self.publisher.last.args
        self.assertTrue(topic.endswith("/update"))
        self.assertEqual(
            json.loads(body),
            {"state": {"desired": {"pmapLearningAllowed": True}}},
        )

    async def test_skip_is_distinct_from_mid_mission_editing(self):
        caps: tuple[CapabilityFields, ...] = ({}, {"mc": 0}, {"mc": 1})
        for cap in caps:
            with self.assertRaises(ValueError):
                await self.client.skip(account_robot("unit", **cap))
        self.publisher.publish.assert_not_called()
        for code in (2, 3):
            robot = account_robot("unit", mc=code)
            self.assertIs(
                robot.capabilities.supports_mid_mission_editing, code == 3
            )
            with patch("roombapy_cloud.controls.time", return_value=123):
                await self.client.skip(robot)
            args, kwargs = self.publisher.last
            self.assertEqual(args[0], "region/robot/things/unit/cmd")
            self.assertEqual(
                json.loads(args[1]),
                {"command": "skip", "time": 123, "initiator": "rmtApp"},
            )
            self.assertEqual(kwargs, {"qos": 1, "retain": False})

    async def test_dock_commands_are_published_to_the_reporting_robot(self):
        # Android DockStatusDataUseCaseImpl, DockStatusProvider and CommandTypeUtil.
        cases: tuple[tuple[DockControl, str, DockFields], ...] = (
            (DockControl.EVACUATE, "evac", {"state": 301}),
            (DockControl.STOP_EVACUATION, "stopevac", {"state": 302}),
            (DockControl.REFILL, "flrefill", {"cap": {"fr": 1}}),
            (DockControl.STOP_REFILL, "stopflrefill", {"cap": {"fr": 1}}),
            (DockControl.WASH_PAD, "washpad", {"cap": {"pw": 1}}),
            (DockControl.STOP_PAD_WASH, "stoppadwash", {"cap": {"pw": 2}}),
            (DockControl.DRY_PAD, "drypad", {"cap": {"pd": 1}}),
            (DockControl.STOP_PAD_DRY, "stoppaddry", {"cap": {"pd": 1}}),
            (DockControl.FLUSH_SLUICE, "flushsluice", {"cap": {"pw": 2}}),
        )
        for control, command, dock in cases:
            with (
                self.subTest(command=command),
                patch("roombapy_cloud.controls.time", return_value=123),
            ):
                fields: DockFields = {"known": True, "id": "base"}
                fields.update(dock)
                state = parse_current_state(
                    {
                        "timestamp": 122,
                        "state": {"reported": {"dock": fields}},
                    },
                    robot_id="robot",
                )
                await self.client.send_dock(state, control)
                args, kwargs = self.publisher.last
                self.assertEqual(args[0], "region/robot/things/robot/cmd")
                self.assertEqual(
                    json.loads(args[1]),
                    {"command": command, "time": 123, "initiator": "rmtApp"},
                )
                self.assertEqual(kwargs, {"qos": 1, "retain": False})

    async def test_unsupported_or_unscoped_dock_requests_do_not_publish(self):
        cases: tuple[tuple[str | None, DockFields, DockControl], ...] = (
            (None, {"known": True, "state": 301}, DockControl.EVACUATE),
            ("unit", {"known": False, "state": 301}, DockControl.EVACUATE),
            (
                "unit",
                {"known": True, "cap": {"pw": 1}},
                DockControl.FLUSH_SLUICE,
            ),
            ("unit", {"known": True, "cap": {"pw": 2}}, DockControl.DRY_PAD),
            ("unit", {"known": True, "cap": {"pd": 1}}, DockControl.WASH_PAD),
            ("unit", {}, DockControl.REFILL),
        )
        for robot_id, dock, control in cases:
            state = parse_current_state(
                {"timestamp": 1, "state": {"reported": {"dock": dock}}},
                robot_id=robot_id,
            )
            with self.assertRaises(ValueError):
                await self.client.send_dock(state, control)
        self.publisher.publish.assert_not_called()


class ScheduleWrites(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.publisher: PublisherMock
        self.client: ControlClient
        self.weekly: ScheduledCleaning
        self.disabled: ScheduledCleaning

    @override
    def setUp(self) -> None:
        self.publisher = PublisherMock()
        self.client = ControlClient(
            self.publisher,
            robot_topic_prefix="region/robot",
            iot_topic_prefix="region/iot",
        )
        self.weekly = ScheduledCleaning(
            days=frozenset({Day.SATURDAY, Day.SUNDAY}),
            local_time=time(0, 5),
            enabled=True,
            repeats_weekly=True,
        )
        self.disabled = ScheduledCleaning(
            days=frozenset({Day.TUESDAY}),
            local_time=time(23, 59),
            enabled=False,
            repeats_weekly=True,
        )

    async def test_legacy_week_starts_sunday_and_keeps_disabled_times(
        self,
    ) -> None:
        # Marconi 3.5.62 stores minutes in two bits per daily slot.
        robot = account_robot("unit", sku="R690020", sched=0)
        weekend = ScheduledCleaning.weekly(
            {Day.SATURDAY, Day.SUNDAY}, time(0, 15)
        )
        disabled = ScheduledCleaning.weekly(
            {Day.TUESDAY}, time(23, 45), enabled=False
        )
        await self.client.replace_schedule(robot, [weekend, disabled])
        args, kwargs = self.publisher.last
        self.assertEqual(args[0], "region/iot/things/unit/shadow/update")
        self.assertEqual(kwargs, {"qos": 1, "retain": False})
        self.assertEqual(
            json.loads(args[1]),
            {
                "state": {
                    "desired": {
                        "cleanSchedule": {
                            "cycle": [
                                "start",
                                "none",
                                "none",
                                "none",
                                "none",
                                "none",
                                "start",
                            ],
                            "h": [0, 0, 23, 0, 0, 0, 0],
                            "m": [15, 0, 45, 0, 0, 0, 15],
                        }
                    }
                }
            },
        )

    async def test_full_week_of_morning_and_evening_cleanings(self) -> None:
        # Classic's kScheduleMultipleMappingMaxCount allows fourteen rows.
        robot = account_robot("unit", ns=1, sched=2)
        entries = [
            ScheduledCleaning.weekly({day}, time(hour))
            for day in Day
            for hour in (8, 18)
        ]
        await self.client.replace_schedule(robot, entries)
        args, _ = self.publisher.last
        expected = [
            {
                "start": {"day": [day], "hour": hour, "min": 0},
                "enabled": True,
                "type": 0,
                "cmdStr": "{'command': 'start'}",
            }
            for day in (1, 2, 3, 4, 5, 6, 0)
            for hour in (8, 18)
        ]
        self.assertEqual(
            json.loads(args[1])["state"]["desired"]["cleanSchedule2"],
            expected,
        )

    async def test_multiple_formats_and_named_shadow_routing(self):
        once = ScheduledCleaning(
            days=frozenset({Day.MONDAY}),
            local_time=time(13),
            enabled=False,
            repeats_weekly=False,
        )
        for sched, command in (
            (1, {"cmd": {"command": "start"}}),
            (2, {"cmdStr": "{'command': 'start'}"}),
            (3, {"cmdStr": "{'command': 'start'}"}),
        ):
            with self.subTest(sched=sched):
                robot = account_robot("unit", ns=1, sched=sched)
                await self.client.replace_schedule(robot, (self.weekly, once))
                args, kwargs = self.publisher.last
                self.assertEqual(
                    args[0],
                    "region/iot/things/unit/shadow/name/rw-schedule/update",
                )
                self.assertEqual(kwargs, {"qos": 1, "retain": False})
                self.assertEqual(
                    json.loads(args[1]),
                    {
                        "state": {
                            "desired": {
                                "cleanSchedule2": [
                                    {
                                        "enabled": True,
                                        "type": 0,
                                        "start": {
                                            "day": [0, 6],
                                            "hour": 0,
                                            "min": 5,
                                        },
                                        **command,
                                    },
                                    {
                                        "enabled": False,
                                        "type": 1,
                                        "start": {
                                            "day": [1],
                                            "hour": 13,
                                            "min": 0,
                                        },
                                        **command,
                                    },
                                ]
                            }
                        }
                    },
                )

    async def test_link_favorite_only_to_matching_new_cleanings(self):
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "morning",
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "unit",
                            "id": "1",
                            "select_all": True,
                            "pmap_id": "obsolete",
                            "params": {"twoPass": False, "noAutoPasses": True},
                        }
                    ],
                }
            ]
        )
        linked = replace(
            self.weekly,
            favorite=favorite,
            preferences=CleaningPreferences(passes=CleaningPasses.SINGLE),
        )
        for sched in (1, 2, 3):
            robot = account_robot("unit", sched=sched, multiPass=2)
            await self.client.replace_schedule(robot, [linked, self.disabled])
            desired = self.publisher.last_shadow_update
            assert "cleanSchedule2" in desired
            first, second = desired["cleanSchedule2"]
            expected = {
                "command": "start",
                "favorite_id": "morning",
                "params": {"twoPass": False, "noAutoPasses": True},
            }
            if sched == 1:
                assert "cmd" in first and "cmd" in second
                self.assertEqual(first["cmd"], expected)
                self.assertEqual(second["cmd"], {"command": "start"})
            else:
                assert "cmdStr" in first and "cmdStr" in second
                self.assertEqual(
                    json.loads(first["cmdStr"].replace("'", '"')), expected
                )
                self.assertEqual(second["cmdStr"], "{'command': 'start'}")
            schedule = parse_schedule(
                {"timestamp": 1, "state": {"reported": desired}}
            )
            self.assertEqual(
                schedule.entries_for_favorite(favorite),
                (present(schedule.entries)[0],),
            )

    async def test_reject_mismatched_links_before_replacing_any_cleanings(
        self,
    ):
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "routine",
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "unit",
                            "id": "1",
                            "select_all": True,
                        }
                    ],
                }
            ]
        )
        linked = replace(self.weekly, favorite=favorite)
        robot = account_robot("unit", sched=1, multiPass=2)
        for incompatible in (
            account_robot("unit", sched=0),
            account_robot("other", sched=1),
        ):
            with self.assertRaises(ValueError):
                await self.client.replace_schedule(incompatible, [linked])
        for entry in (
            replace(
                linked,
                preferences=CleaningPreferences(passes=CleaningPasses.DOUBLE),
            ),
            replace(linked, favorite=replace(favorite, smart_clean=True)),
            replace(
                linked,
                favorite=replace(favorite, commands=favorite.commands * 2),
            ),
        ):
            with self.assertRaises(ValueError):
                await self.client.replace_schedule(
                    robot, [self.disabled, entry]
                )
        self.publisher.publish.assert_not_awaited()

    async def test_clearing_writes_an_empty_array(self):
        await self.client.replace_schedule(account_robot("unit", sched=1), [])
        args, _ = self.publisher.last
        self.assertEqual(
            json.loads(args[1]), {"state": {"desired": {"cleanSchedule2": []}}}
        )

    async def test_invalid_replacements_never_publish(self):
        daily = account_robot("unit", sched=0)
        once = ScheduledCleaning(
            days=frozenset({Day.FRIDAY}),
            local_time=time(12),
            enabled=True,
            repeats_weekly=False,
        )
        with self.assertRaises(ValueError):
            await self.client.replace_schedule(daily, [once])
        with self.assertRaises(ValueError):
            await self.client.replace_schedule(
                daily, [self.weekly, self.weekly]
            )
        with self.assertRaises(ValueError):
            await self.client.replace_schedule(
                account_robot("unit", sched=8), []
            )
        with self.assertRaises(ValueError):
            await self.client.replace_schedule(
                account_robot("unit", sched=2), [self.weekly] * 22
            )
        self.publisher.publish.assert_not_called()

    def test_schedule_format_rejects_boolean_code(self):
        self.assertRaises(TypeError, account_robot, "unit", sched=True)

    def test_local_times_and_days_are_explicit(self):
        cases: tuple[tuple[frozenset[Day], time], ...] = (
            (frozenset(), time(9)),
            (self.weekly.days, time(9, tzinfo=UTC)),
            (self.weekly.days, time(9, 0, 1)),
        )
        for days, local in cases:
            with self.assertRaises(ValueError):
                ScheduledCleaning(
                    days=days,
                    local_time=local,
                    enabled=True,
                    repeats_weekly=True,
                )

    async def test_targeted_schedule_preserves_area_types_and_version(self):
        # Constructed namespaced ID collision and an apostrophe in a map identifier.
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor'1",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "user",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="unit",
        )
        targets = (
            AreaTarget("3", AreaType.ZONE),
            AreaTarget("3", AreaType.ROOM),
        )
        selection = ScheduledAreas(
            smart_map=floor, targets=targets, ordered=True
        )
        targeted = replace(self.disabled, areas=selection)
        expected = {
            "command": "start",
            "pmap_id": "floor'1",
            "user_pmapv_id": "user",
            "ordered": 1,
            "regions": [
                {"region_id": "3", "type": "zid"},
                {"region_id": "3", "type": "rid"},
            ],
        }
        for sched in (1, 2, 3):
            with self.subTest(sched=sched):
                robot = account_robot("unit", sched=sched, maps=3, pmaps=5)
                await self.client.replace_schedule(
                    robot, [self.weekly, targeted]
                )
                desired = self.publisher.last_shadow_update
                assert "cleanSchedule2" in desired
                first, second = desired["cleanSchedule2"]
                self.assertTrue(first["enabled"])
                self.assertFalse(second["enabled"])
                if sched == 1:
                    assert "cmd" in second
                    self.assertEqual(second["cmd"], expected)
                else:
                    assert "cmdStr" in second
                    # Sapphire scheduler 0x107780 converts every apostrophe before json_loads.
                    self.assertEqual(
                        json.loads(second["cmdStr"].replace("'", '"')),
                        expected,
                    )
                parsed = parse_schedule(
                    {"timestamp": 1, "state": {"reported": desired}}
                )
                entries = present(parsed.entries)
                self.assertIsNone(entries[0].command.targets)
                self.assertEqual(entries[1].command.targets, targets)

    async def test_link_preserves_target_identity_order_and_user_version(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "user",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="unit",
        )
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "desk",
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "unit",
                            "id": "1",
                            "select_all": False,
                            "pmap_id": "floor",
                            "user_pmapv_id": "user",
                            "ordered": 1,
                            "regions": [
                                {"region_id": "3", "type": "zid"},
                                {"region_id": "3", "type": "rid"},
                            ],
                        }
                    ],
                }
            ]
        )
        areas = ScheduledAreas(
            smart_map=floor,
            ordered=True,
            targets=(
                AreaTarget("3", AreaType.ZONE),
                AreaTarget("3", AreaType.ROOM),
            ),
        )
        robot = account_robot("unit", sched=1, maps=3, pmaps=5)
        for selection in (
            None,
            replace(areas, ordered=False),
            replace(areas, targets=areas.targets[::-1]),
            replace(
                areas, smart_map=replace(floor, user_map_version_id="changed")
            ),
        ):
            with self.assertRaisesRegex(ValueError, "favorite"):
                await self.client.replace_schedule(
                    robot,
                    [replace(self.weekly, favorite=favorite, areas=selection)],
                )
        self.publisher.publish.assert_not_awaited()
        await self.client.replace_schedule(
            robot, [replace(self.weekly, favorite=favorite, areas=areas)]
        )
        desired = self.publisher.last_shadow_update
        assert "cleanSchedule2" in desired
        row = desired["cleanSchedule2"][0]
        assert "cmd" in row and "favorite_id" in row["cmd"]
        self.assertEqual(row["cmd"]["favorite_id"], "desk")

    async def test_recorded_room_options_cannot_be_silently_dropped(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "map",
                    "active_pmapv_id": "v",
                    "user_pmapv_id": "u",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "Room"}]
                    },
                }
            ],
            robot_id="unit",
        )
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "routine",
                    "commanddefs": [
                        {
                            "command": "start",
                            "regions": [
                                {
                                    "region_id": "1",
                                    "type": "rid",
                                    "params": {"twoPass": True},
                                }
                            ],
                        }
                    ],
                }
            ]
        )
        targets = present(favorite.commands[0].targets)
        robot = account_robot("unit", sched=1, maps=3, pmaps=5)
        with self.assertRaisesRegex(ValueError, "parameters"):
            await self.client.clean_areas(robot, floor, targets, ordered=True)
        selection = ScheduledAreas(
            smart_map=floor, targets=targets, ordered=True
        )
        with self.assertRaisesRegex(ValueError, "parameters"):
            await self.client.replace_schedule(
                robot, [replace(self.weekly, areas=selection)]
            )
        self.publisher.publish.assert_not_called()

    async def test_invalid_area_cancels_entire_schedule_before_publish(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "map",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "revision",
                    "active_pmapv_details": {
                        "zones": [{"id": "1", "name": "Desk"}]
                    },
                }
            ],
            robot_id="unit",
        )
        zone = AreaTarget("1", AreaType.ZONE)
        for robot, targets in (
            (account_robot("unit", sched=0, maps=3, pmaps=5), (zone,)),
            (account_robot("other", sched=1, maps=3, pmaps=5), (zone,)),
            (account_robot("unit", sched=2, maps=3, pmaps=6), (zone,)),
            (account_robot("unit", sched=1, maps=3, pmaps=5), ()),
            (
                account_robot("unit", sched=1, maps=3, pmaps=5),
                (AreaTarget("1", AreaType.ROOM),),
            ),
        ):
            selection = ScheduledAreas(
                smart_map=floor, targets=targets, ordered=False
            )
            with self.assertRaises(ValueError):
                await self.client.replace_schedule(
                    robot,
                    [self.weekly, replace(self.disabled, areas=selection)],
                )
        self.publisher.publish.assert_not_called()

    async def test_whole_home_preferences_match_android_power_and_pass_pairs(
        self,
    ):
        robot = account_robot(
            "unit",
            sku="s950020",
            maps=3,
            pmaps=10,
            multiPass=2,
            carpetBoost=1,
            gentle=1,
        )
        for power, boost, high in (
            (VacuumPower.LOW, False, False),
            (VacuumPower.NORMAL, True, False),
            (VacuumPower.HIGH, False, True),
        ):
            preferences = CleaningPreferences(
                passes=CleaningPasses.DOUBLE,
                vacuum_power=power,
                careful_drive=False,
            )
            await self.client.start(robot, preferences=preferences)
            immediate = self.publisher.last_command
            assert "command" in immediate and "params" in immediate
            self.assertEqual(immediate["command"], "start")
            self.assertEqual(
                immediate["params"],
                {
                    "twoPass": True,
                    "noAutoPasses": True,
                    "carpetBoost": boost,
                    "vacHigh": high,
                    "gentleMode": 0,
                },
            )
            assert "gentleMode" in immediate["params"]
            self.assertIs(type(immediate["params"]["gentleMode"]), int)

    async def test_area_preferences_apply_to_the_mission_and_omit_unset_options(
        self,
    ):
        robot = account_robot("unit", sched=1, maps=3, pmaps=5, multiPass=2)
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "user_pmapv_id": "user",
                    "active_pmapv_id": "active",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "Room"}]
                    },
                }
            ],
            robot_id="unit",
        )
        targets = (AreaTarget("1", AreaType.ROOM),)
        preferences = CleaningPreferences(passes=CleaningPasses.SINGLE)
        await self.client.clean_areas(
            robot, floor, targets, ordered=True, preferences=preferences
        )
        immediate = self.publisher.last_command
        areas = ScheduledAreas(smart_map=floor, targets=targets, ordered=True)
        await self.client.replace_schedule(
            robot, [replace(self.weekly, areas=areas, preferences=preferences)]
        )
        desired = self.publisher.last_shadow_update
        assert "cleanSchedule2" in desired
        row = desired["cleanSchedule2"][0]
        assert "cmd" in row
        scheduled = row["cmd"]
        for command in (immediate, scheduled):
            assert "params" in command and "regions" in command
            self.assertEqual(
                command["params"], {"twoPass": False, "noAutoPasses": True}
            )
            self.assertEqual(
                command["regions"], [{"region_id": "1", "type": "rid"}]
            )
        self.assertNotIn("time", scheduled)
        self.assertNotIn("initiator", scheduled)

    async def test_unsupported_preferences_do_not_publish_a_partial_request(
        self,
    ):
        single = CleaningPreferences(passes=CleaningPasses.SINGLE)
        for robot, preferences in (
            (account_robot("unit", multiPass=0), single),
            (account_robot("unit", sku="m610020", multiPass=2), single),
            (
                account_robot(
                    "unit", sku="s950020", maps=3, pmaps=5, carpetBoost=1
                ),
                CleaningPreferences(vacuum_power=VacuumPower.NORMAL),
            ),
            (
                account_robot(
                    "unit", sku="s950020", maps=3, pmaps=10, gentle=0
                ),
                CleaningPreferences(careful_drive=True),
            ),
        ):
            with self.assertRaises(ValueError):
                await self.client.start(robot, preferences=preferences)
        with self.assertRaises(ValueError):
            await self.client.replace_schedule(
                account_robot("unit", sched=0, multiPass=2),
                [replace(self.weekly, preferences=single)],
            )
        self.publisher.publish.assert_not_called()

    async def test_combo_area_settings_remain_separate_from_mission_settings(
        self,
    ):
        robot = account_robot(
            "unit",
            sku="X010020",
            maps=3,
            pmaps=9,
            oMode=334,
            scrub=1,
            sched=2,
            multiPass=2,
        )
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "user_pmapv_id": "user",
                    "active_pmapv_id": "active",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="unit",
        )
        combined = CleaningPreferences(
            operating_mode=OperatingMode.VACUUMING | OperatingMode.MOPPING,
            pad_wetness=PadWetness.MODERATE,
            scrub=False,
        )
        mop = CleaningPreferences(
            operating_mode=OperatingMode.MOPPING,
            pad_wetness=PadWetness.WET,
            scrub=True,
        )
        targets = (
            AreaTarget("3", AreaType.ROOM, preferences=combined),
            AreaTarget("3", AreaType.ZONE, preferences=mop),
        )
        preferences = CleaningPreferences(passes=CleaningPasses.SINGLE)
        await self.client.clean_areas(
            robot, floor, targets, ordered=True, preferences=preferences
        )
        immediate = self.publisher.last_command
        selection = ScheduledAreas(
            smart_map=floor, targets=targets, ordered=True
        )
        await self.client.replace_schedule(
            robot,
            [replace(self.weekly, areas=selection, preferences=preferences)],
        )
        desired = self.publisher.last_shadow_update
        assert "cleanSchedule2" in desired
        row = desired["cleanSchedule2"][0]
        assert "cmdStr" in row
        scheduled = cast(
            "CommandPayload", json.loads(row["cmdStr"].replace("'", '"'))
        )
        for command in (immediate, scheduled):
            assert "params" in command and "regions" in command
            self.assertEqual(
                command["params"], {"twoPass": False, "noAutoPasses": True}
            )
            self.assertEqual(
                command["regions"],
                [
                    {
                        "region_id": "3",
                        "type": "rid",
                        "params": {
                            "operatingMode": 6,
                            "padWetness": {"disposable": 2, "reusable": 2},
                            "swScrub": 0,
                        },
                    },
                    {
                        "region_id": "3",
                        "type": "zid",
                        "params": {
                            "operatingMode": 4,
                            "padWetness": {"disposable": 3, "reusable": 3},
                            "swScrub": 1,
                        },
                    },
                ],
            )
            encoded = json.dumps(command, separators=(",", ":"))
            self.assertIn('"swScrub":0', encoded)
            self.assertIn('"swScrub":1', encoded)

    async def test_mop_only_capability_is_not_the_mopping_command_value(self):
        robot = account_robot("unit", sku="c710020", maps=3, pmaps=9, oMode=6)
        self.assertFalse(robot.capabilities.supports_mop_only)
        for mode in (
            OperatingMode.MOP_ONLY,
            OperatingMode.SCRUBBING,
            OperatingMode.VIDEO_STREAMING,
        ):
            self.assertRaises(
                ValueError, CleaningPreferences, operating_mode=mode
            )
        for prefs in (
            CleaningPreferences(operating_mode=OperatingMode.MOPPING),
            CleaningPreferences(
                operating_mode=OperatingMode.VACUUMING,
                pad_wetness=PadWetness.DAMP,
            ),
            CleaningPreferences(
                operating_mode=OperatingMode.MOPPING | OperatingMode.VACUUMING,
                scrub=True,
            ),
        ):
            with self.assertRaises(ValueError):
                await self.client.start(robot, preferences=prefs)
        self.publisher.publish.assert_not_called()
        await self.client.start(
            robot,
            preferences=CleaningPreferences(
                operating_mode=OperatingMode.VACUUMING
            ),
        )
        self.assertEqual(
            json.loads(self.publisher.last.args[1])["params"],
            {"operatingMode": 2},
        )

    async def test_mop_wetness_without_combo_mode(self):
        robot = account_robot("unit", sku="m610020", maps=3, pmaps=9, sched=1)
        prefs = CleaningPreferences(pad_wetness=PadWetness.DAMP)
        await self.client.start(robot, preferences=prefs)
        self.assertEqual(
            json.loads(self.publisher.last.args[1])["params"],
            {"padWetness": {"disposable": 1, "reusable": 1}},
        )

        with self.assertRaisesRegex(ValueError, "Scheduled preferences"):
            await self.client.replace_schedule(
                robot, [replace(self.weekly, preferences=prefs)]
            )
        self.publisher.publish.assert_awaited_once()
