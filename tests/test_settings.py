"""Constructed Classic settings exchanges based on Android's AWS IoT serializers."""

import json
import unittest
from concurrent.futures import Future
from datetime import timedelta
from typing import TYPE_CHECKING, Never, TypedDict, Unpack, cast, override

from awscrt.mqtt_request_response import (
    RequestOptions,
    Response,
    StreamingOperationOptions,
)

from roombapy_cloud import (
    BinDetection,
    CleaningPasses,
    CleaningPreferences,
    ObstacleAvoidance,
    PadWetness,
    PassOverlap,
    RobotVoice,
    SuctionLevel,
    VacuumPower,
)
from roombapy_cloud.account import (
    AccountRobot,
    CapabilityFields,
    parse_account_robots,
)
from roombapy_cloud.client import ShadowClient
from roombapy_cloud.controls import ControlClient, RobotPreferences
from roombapy_cloud.lights import (
    LightOption,
    LightPreferenceRecord,
    LightSetting,
    parse_light_options,
)
from roombapy_cloud.shadows import (
    PrecheckFields,
    ReportedFields,
    RobotSettings,
    ShadowSnapshot,
    ShadowState,
    parse_identity,
    parse_schedule,
    parse_settings,
)
from tests.assertions import present
from tests.publisher import PublisherMock

if TYPE_CHECKING:
    from roombapy_cloud.pads import PadWetnessFields


def robot(
    sku: str = "s950020", **cap: Unpack[CapabilityFields]
) -> AccountRobot:
    (device,) = parse_account_robots(
        {"robots": {"unit": {"sku": sku, "password": "dummy", "cap": cap}}}
    )
    return device


class DesiredSettingsState(TypedDict):
    desired: dict[str, object]


class DesiredSettingsUpdate(TypedDict):
    state: DesiredSettingsState


class PrecheckChanges(TypedDict, total=False):
    enabled: bool
    lead_time: timedelta


class SettingsWrites(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.publisher: PublisherMock
        self.controls: ControlClient

    @override
    def setUp(self) -> None:
        self.publisher = PublisherMock()
        self.controls = ControlClient(
            self.publisher, robot_topic_prefix="robot", iot_topic_prefix="iot"
        )

    def published(self, suffix: str = "") -> DesiredSettingsUpdate:
        args, kwargs = self.publisher.last
        self.assertEqual(args[0], f"iot/things/unit/shadow{suffix}/update")
        self.assertEqual(kwargs, {"qos": 1, "retain": False})
        return cast("DesiredSettingsUpdate", json.loads(args[1]))

    async def test_readiness_switch_and_lead_time_are_independent(self):
        current = parse_settings(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "precheck": cast(
                            "PrecheckFields",
                            cast(
                                "object",
                                {
                                    "readiness": 1,
                                    "readinessTm": 1800,
                                    "weather": 1,
                                },
                            ),
                        )
                    }
                },
            },
            robot_id="unit",
        )
        cases: tuple[tuple[PrecheckChanges, dict[str, int]], ...] = (
            ({"enabled": False}, {"readiness": 0}),
            ({"lead_time": timedelta(0)}, {"readinessTm": 0}),
            (
                {"enabled": True, "lead_time": timedelta(minutes=15)},
                {"readiness": 1, "readinessTm": 900},
            ),
        )
        for options, expected in cases:
            await self.controls.set_readiness_precheck(
                robot(ns=1),
                current,
                enabled=options.get("enabled"),
                lead_time=options.get("lead_time"),
            )
            sent = self.published("/name/rw-settings")["state"]["desired"]
            self.assertEqual(sent, {"precheck": expected})
            precheck = sent["precheck"]
            assert isinstance(precheck, dict)
            for value in cast("dict[str, object]", precheck).values():
                self.assertIs(type(value), int)

    async def test_precheck_rejects_invalid_or_unreported_fields_before_publish(
        self,
    ):
        cases: tuple[tuple[PrecheckFields, PrecheckChanges], ...] = (
            (
                {"readiness": 1},
                {"enabled": False, "lead_time": timedelta(minutes=1)},
            ),
            ({"readinessTm": 0}, {"enabled": True}),
            ({"readinessTm": 0}, {"lead_time": timedelta(milliseconds=100)}),
            ({"readinessTm": 0}, {"lead_time": timedelta(seconds=-1)}),
            ({"readinessTm": 0}, {"lead_time": timedelta(seconds=2**31)}),
            ({"readiness": 1}, {}),
        )
        for reported, change in cases:
            settings = parse_settings(
                {
                    "timestamp": 1,
                    "state": {"reported": {"precheck": reported}},
                },
                robot_id="unit",
            )
            with self.assertRaises((TypeError, ValueError)):
                await self.controls.set_readiness_precheck(
                    robot(),
                    settings,
                    enabled=change.get("enabled"),
                    lead_time=change.get("lead_time"),
                )
        self.publisher.publish.assert_not_awaited()

    def test_precheck_distinguishes_zero_and_missing_reports(self):
        def parse(value: PrecheckFields) -> RobotSettings:
            return parse_settings(
                {"timestamp": 1, "state": {"reported": {"precheck": value}}}
            )

        self.assertIsNone(
            parse(
                cast("PrecheckFields", cast("object", {"weather": 0}))
            ).readiness_precheck_enabled
        )
        self.assertEqual(
            parse({"readinessTm": 0}).readiness_precheck_lead_time,
            timedelta(0),
        )

    async def test_robot_name_uses_utf8_byte_limit_and_preserves_spaces(self):
        for name in ("é" * 8, " Dust Bunny ", "掃除機", "A's robot"):
            await self.controls.set_name(robot(ns=1), name)
            self.assertEqual(
                self.published("/name/rw-settings"),
                {"state": {"desired": {"name": name}}},
            )

    async def test_invalid_names_are_not_published_or_echoed(self):
        for name in (
            "",
            "   ",
            "é" * 8 + "x",
            "a/b",
            "a\\b",
            'a"b',
            "a\x00b",
            "a\nb",
            "a\x1fb",
            "a\x7fb",
        ):
            with (
                self.subTest(name=name),
                self.assertRaises(ValueError) as failure,
            ):
                await self.controls.set_name(robot(), name)
            if name:
                self.assertNotIn(name, str(failure.exception))
        self.publisher.publish.assert_not_called()

    def test_reported_name_is_private_and_independent_of_desired(self):
        state: ShadowState = {"reported": {}, "desired": {"name": "Requested"}}
        snapshot: ShadowSnapshot = {"timestamp": 1, "state": state}
        self.assertIsNone(parse_settings(snapshot).name)
        state["reported"]["name"] = "Private name"
        settings = parse_settings(snapshot)
        self.assertEqual(settings.name, "Private name")
        self.assertNotIn("Private name", repr(settings))

    async def test_persistent_careful_drive_uses_a_numeric_switch(self):
        for enabled in (False, True):
            await self.controls.update_settings(
                robot(gentle=1, ns=1), careful_drive=enabled
            )
            desired = self.published("/name/rw-settings")["state"]["desired"]
            self.assertEqual(desired, {"gentleMode": 1 if enabled else 0})
            self.assertIs(type(desired["gentleMode"]), int)
        settings = parse_settings(
            {"timestamp": 1, "state": {"reported": {"gentleMode": 2}}}
        )
        self.assertIs(settings.careful_drive, True)
        with self.assertRaises(TypeError):
            parse_settings(
                {"timestamp": 1, "state": {"reported": {"gentleMode": False}}}
            )

    async def test_mission_support_does_not_enable_a_persistent_switch(self):
        device = robot(maps=3, pmaps=10, gentle=2)
        self.assertTrue(device.capabilities.supports_mission_careful_drive)
        self.assertFalse(device.capabilities.supports_careful_drive)
        with self.assertRaises(ValueError):
            await self.controls.update_settings(device, careful_drive=True)
        self.publisher.publish.assert_not_called()

    async def test_voice_uses_the_target_robots_index_including_zero(self):
        def settings(owner: str, index: int) -> RobotSettings:
            return parse_settings(
                {
                    "timestamp": 1,
                    "state": {
                        "reported": {
                            "langs": [{"de-DE": 9}, {"en-US": index}],
                            "language": index,
                        }
                    },
                },
                robot_id=owner,
            )

        source = settings("other", 4)
        target = settings("unit", 0)
        self.assertEqual(target.voice, RobotVoice("en-US"))
        with self.assertRaises(ValueError):
            await self.controls.set_voice(
                robot(), source, present(source.voice)
            )
        await self.controls.set_voice(robot(), target, present(source.voice))
        self.assertEqual(
            self.published(), {"state": {"desired": {"language": 0}}}
        )

    async def test_voice_pack_preserves_variants_and_rejects_unlisted_voices(
        self,
    ):
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "langs2": {
                            "sLang": "en-US_1",
                            "dLangs": {"langs": ["en-US_1"]},
                            "uLangs": {"langs": ["en-US_2"]},
                        }
                    }
                },
            },
            robot_id="unit",
        )
        self.assertEqual(
            settings.available_voices,
            (RobotVoice("en-US", "1"), RobotVoice("en-US", "2")),
        )
        with self.assertRaises(ValueError):
            await self.controls.set_voice(
                robot(), settings, RobotVoice("en-US")
            )
        self.publisher.publish.assert_not_called()
        await self.controls.set_voice(
            robot(ns=1), settings, RobotVoice("en-US", "2")
        )
        self.assertEqual(
            self.published("/name/rw-settings"),
            {"state": {"desired": {"langs2": {"sLang": "en-US_2"}}}},
        )

    def test_unmatched_voice_selection(self):
        def read(**data: Unpack[ReportedFields]) -> RobotSettings:
            return parse_settings(
                {"timestamp": 1, "state": {"reported": data}}
            )

        settings = read(langs=[{"de-DE": 0}], language=4)
        self.assertIsNone(settings.voice)
        self.assertEqual(read(langs=[]).available_voices, ())

    async def test_m6_pass_overlap_presets(self):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            device = robot("m610020", ns=ns)
            for preset, percent in (
                (PassOverlap.EXTENDED_CLEAN, 25),
                (PassOverlap.DETAIL_CLEAN, 67),
                (PassOverlap.DEEP_CLEAN, 85),
            ):
                with self.subTest(ns=ns, preset=preset):
                    await self.controls.set_pass_overlap(device, preset)
                    self.assertEqual(
                        self.published(suffix),
                        {"state": {"desired": {"rankOverlap": percent}}},
                    )
                    settings = parse_settings(
                        {
                            "timestamp": 1,
                            "state": {"reported": {"rankOverlap": percent}},
                        }
                    )
                    self.assertIs(settings.pass_overlap, preset)

    async def test_overlap_report_does_not_grant_control(self):
        for sku in ("i710020", "c710020", "x010020", "R111840"):
            with self.subTest(sku=sku), self.assertRaises(ValueError):
                await self.controls.set_pass_overlap(
                    robot(sku), PassOverlap.DEEP_CLEAN
                )
        self.publisher.publish.assert_not_awaited()

    def test_overlap_preserves_other_percentages_with_android_bounds(self):
        for value, expected in ((-1, 0), (15, 15), (101, 100)):
            settings = parse_settings(
                {"timestamp": 1, "state": {"reported": {"rankOverlap": value}}}
            )
            self.assertEqual(settings.pass_overlap, expected)

    async def test_bin_detection_uses_integer_settings_on_both_layouts(self):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            device = robot("i515020", ns=ns, addOnHw=3)
            for code, mode in (
                (0, BinDetection.NO_COMBO_BIN),
                (1, BinDetection.COMBO_BIN_MANUAL),
                (2, BinDetection.COMBO_BIN_AUTOMATIC),
            ):
                with self.subTest(ns=ns, code=code):
                    settings = parse_settings(
                        {
                            "timestamp": 1,
                            "state": {"reported": {"binTypeDetect": code}},
                        },
                        robot_id="unit",
                    )
                    self.assertIs(settings.bin_detection, mode)
                    await self.controls.set_bin_detection(
                        device, settings, mode
                    )
                    patch = self.published(suffix)
                    self.assertEqual(
                        patch, {"state": {"desired": {"binTypeDetect": code}}}
                    )
                    self.assertIs(
                        type(patch["state"]["desired"]["binTypeDetect"]), int
                    )

    async def test_bin_detection_requires_robot_report_and_explicit_mode(self):
        device = robot("i515020", addOnHw=3)
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {}, "desired": {"binTypeDetect": 2}},
        }
        mode = BinDetection.COMBO_BIN_AUTOMATIC
        with self.assertRaises(ValueError):
            await self.controls.set_bin_detection(
                device, parse_settings(snapshot, robot_id="unit"), mode
            )
        snapshot["state"]["reported"]["binTypeDetect"] = 7
        settings = parse_settings(snapshot, robot_id="unit")
        self.assertEqual(settings.bin_detection, 7)
        with self.assertRaises(ValueError):
            await self.controls.set_bin_detection(
                device, parse_settings(snapshot, robot_id="other"), mode
            )
        snapshot["state"]["reported"]["binTypeDetect"] = True
        self.assertRaises(TypeError, parse_settings, snapshot)
        self.publisher.publish.assert_not_awaited()

    async def test_named_shadow_patch_and_independent_report(self):
        device = robot(ns=1, multiPass=2, carpetBoost=1, edge=1)
        await self.controls.update_settings(
            device,
            passes=CleaningPasses.AUTO,
            vacuum_power=VacuumPower.NORMAL,
            pause_on_full_bin=False,
            edge_cleaning=True,
        )
        patch = self.published("/name/rw-settings")
        self.assertEqual(
            patch,
            {
                "state": {
                    "desired": {
                        "twoPass": False,
                        "noAutoPasses": False,
                        "carpetBoost": True,
                        "vacHigh": False,
                        "binPause": False,
                        "openOnly": False,
                    }
                }
            },
        )
        pending = parse_settings(
            {
                "timestamp": 1,
                "state": {
                    "desired": patch["state"]["desired"],
                    "reported": {
                        "twoPass": True,
                        "noAutoPasses": True,
                        "carpetBoost": False,
                        "vacHigh": True,
                        "openOnly": True,
                    },
                },
            }
        )
        self.assertIs(pending.passes, CleaningPasses.DOUBLE)
        self.assertIs(pending.vacuum_power, VacuumPower.HIGH)
        self.assertFalse(pending.edge_cleaning)
        self.assertIsNone(pending.pause_on_full_bin)

    async def test_switch_encodings_and_sibling_fields(self):
        device = robot("X010020", pw=1, pd=1)
        await self.controls.update_settings(
            device, pause_on_dirty_pad=True, pad_drying_allowed=False
        )
        desired = self.published()["state"]["desired"]
        self.assertEqual(desired, {"padDirtyPause": 1, "padDryAllowed": 0})
        self.assertTrue(all(type(v) is int for v in desired.values()))
        await self.controls.update_settings(
            robot(multiPass=3), passes=CleaningPasses.SINGLE
        )
        self.assertEqual(
            self.published(),
            {"state": {"desired": {"twoPass": False, "noAutoPasses": True}}},
        )

    async def test_suction_control_uses_profile_levels_and_integer_shadow_field(
        self,
    ):
        for sku, ns, suffix, codes in (
            ("Q012020", 0, "", (1, 2, 3)),
            ("y014020", 1, "/name/rw-settings", (1, 2, 3)),
            ("q051020", 1, "/name/rw-settings", (1, 2, 3, 4)),
            ("Y051020", 0, "", (1, 2, 3, 4)),
        ):
            with self.subTest(sku=sku):
                device = robot(sku, ns=ns, suctionLvl=1)
                self.assertEqual(
                    tuple(
                        level.value
                        for level in present(device.suction_level_options)
                    ),
                    codes,
                )
                for code in codes:
                    level = SuctionLevel(code)
                    await self.controls.update_settings(
                        device, suction_level=level
                    )
                    update = self.published(suffix)
                    self.assertEqual(
                        update, {"state": {"desired": {"suctionLevel": code}}}
                    )
                    self.assertIs(
                        type(update["state"]["desired"]["suctionLevel"]), int
                    )
                    snapshot: ShadowSnapshot = {
                        "timestamp": 2,
                        "state": {
                            "reported": {
                                "sku": sku,
                                "cap": {"suctionLvl": 1},
                                "suctionLevel": code,
                            }
                        },
                    }
                    self.assertTrue(
                        parse_identity(
                            snapshot
                        ).capabilities.supports_suction_level
                    )
                    settings = parse_settings(snapshot)
                    self.assertIs(settings.suction_level, level)
                    self.assertIsNone(settings.vacuum_power)

    async def test_suction_requires_confirmed_support_and_profile_choice(self):
        unknown = robot("Q051020")
        self.assertIsNone(unknown.suction_level_options)
        self.assertEqual(
            robot("Q051020", suctionLvl=0).suction_level_options, ()
        )
        self.assertIsNone(
            robot("Q051020", suctionLvl=-1).suction_level_options
        )
        self.assertRaises(TypeError, robot, "Q051020", suctionLvl=True)
        with self.assertRaises(ValueError):
            await self.controls.update_settings(
                robot("Q051020", suctionLvl=1, carpetBoost=1),
                suction_level=SuctionLevel.HIGH,
                vacuum_power=VacuumPower.LOW,
            )
        for device, level in (
            (unknown, SuctionLevel.LOW),
            (robot("Q051020", suctionLvl=0), SuctionLevel.LOW),
            (robot("Q012020", suctionLvl=4), SuctionLevel.TURBO),
            (robot("i710020", suctionLvl=1), SuctionLevel.HIGH),
        ):
            with self.assertRaises(ValueError):
                await self.controls.update_settings(
                    device, suction_level=level
                )
        self.publisher.publish.assert_not_awaited()

    def test_suction_report_preserves_unknown_codes_and_distinguishes_capability(
        self,
    ):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {"cap": {"suctionLvl": 1}}},
        }
        self.assertIsNone(parse_settings(snapshot).suction_level)
        for code in (0, 9):
            snapshot["state"]["reported"]["suctionLevel"] = code
            self.assertEqual(parse_settings(snapshot).suction_level, code)
        snapshot["state"]["reported"]["suctionLevel"] = True
        self.assertRaises(TypeError, parse_settings, snapshot)

    async def test_profile_light_codes_are_independent_of_option_index(self):
        # Constructed profiles with nonsequential codes and a shared zero.
        for name, setting, field, ns, suffix in (
            (
                "charge_lr_pattern",
                LightSetting.CHARGING_RING,
                "chrgLrPtrn",
                1,
                "/name/rw-settings",
            ),
            ("display_light", LightSetting.DISPLAY, "dispLight", 0, ""),
        ):
            with self.subTest(setting=setting):
                options = parse_light_options(
                    {"type": name, "format": "integer", "values": [7, 0, 3]},
                    robot_id="unit",
                )
                self.assertEqual(
                    [option.code for option in options], [7, 0, 3]
                )
                self.assertIs(options[0].setting, setting)
                initial: ReportedFields = (
                    {"chrgLrPtrn": 0}
                    if setting is LightSetting.CHARGING_RING
                    else {"dispLight": 0}
                )
                snapshot: ShadowSnapshot = {
                    "timestamp": 1,
                    "state": {"reported": initial},
                }
                settings = parse_settings(snapshot, robot_id="unit")
                for option in options[:2]:
                    await self.controls.set_light(
                        robot(ns=ns), settings, option
                    )
                    update = self.published(suffix)
                    self.assertEqual(
                        update, {"state": {"desired": {field: option.code}}}
                    )
                    self.assertIs(type(update["state"]["desired"][field]), int)
                    snapshot["state"]["reported"] = cast(
                        "ReportedFields",
                        cast("object", update["state"]["desired"]),
                    )
                    settings = parse_settings(snapshot, robot_id="unit")
                    if setting is LightSetting.CHARGING_RING:
                        self.assertEqual(
                            settings.charging_light_pattern, option.code
                        )
                        self.assertIsNone(settings.display_light)
                    else:
                        self.assertEqual(settings.display_light, option.code)
                        self.assertIsNone(settings.charging_light_pattern)

    async def test_light_option_and_report_must_match_device_and_setting(self):
        profile: LightPreferenceRecord = {
            "type": "display_light",
            "format": "integer",
            "values": [1],
        }
        (option,) = parse_light_options(profile, robot_id="unit")
        (foreign,) = parse_light_options(profile, robot_id="other")
        cases: tuple[tuple[str, ReportedFields, LightOption], ...] = (
            ("unit", {"chrgLrPtrn": 0}, option),
            ("unit", {"dispLight": 0}, foreign),
            ("other", {"dispLight": 0}, option),
        )
        for identity, reported, choice in cases:
            settings = parse_settings(
                {"timestamp": 1, "state": {"reported": reported}},
                robot_id=identity,
            )
            with self.assertRaises(ValueError):
                await self.controls.set_light(robot(), settings, choice)
        self.publisher.publish.assert_not_awaited()

    def test_light_profile_rejects_non_integer_choices(self):
        profile: LightPreferenceRecord = {
            "type": "charge_lr_pattern",
            "format": "integer",
            "values": [0],
        }
        for change in (
            {"format": "bool"},
            {"values": [True]},
            {"values": ["1"]},
            {"values": [2**31]},
        ):
            with self.assertRaises((TypeError, ValueError)):
                parse_light_options(
                    cast(
                        "LightPreferenceRecord",
                        cast("object", {**profile, **change}),
                    ),
                    robot_id="unit",
                )
        with self.assertRaises(TypeError):
            parse_settings(
                {"timestamp": 1, "state": {"reported": {"dispLight": True}}}
            )

    async def test_map_switches_update_independently_of_maps_and_schedules(
        self,
    ):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            device = robot(
                "i710020", ns=ns, maps=3, pmaps=5, wDevLoc=2, bleDevLoc=1
            )
            for value in (True, False):
                for changes, key in (
                    (
                        RobotPreferences(map_upload_allowed=value),
                        "mapUploadAllowed",
                    ),
                    (
                        RobotPreferences(map_learning_allowed=value),
                        "pmapLearningAllowed",
                    ),
                    (
                        RobotPreferences(continuous_learning_allowed=value),
                        "pmapCL",
                    ),
                    (
                        RobotPreferences(
                            wifi_device_localization_allowed=value
                        ),
                        "wDevLoc",
                    ),
                    (
                        RobotPreferences(
                            ble_device_localization_allowed=value
                        ),
                        "bleDevLoc",
                    ),
                ):
                    with self.subTest(ns=ns, key=key, value=value):
                        self.publisher.publish.reset_mock()
                        await self.controls.update_settings(device, **changes)
                        self.publisher.publish.assert_awaited_once()
                        payload = self.published(suffix)
                        self.assertEqual(
                            payload, {"state": {"desired": {key: value}}}
                        )
                        self.assertIs(payload["state"]["desired"][key], value)

    async def test_robot_avoidance_modes_are_numbers_not_switches(self):
        for mode, code in (
            (ObstacleAvoidance.AUTOMATIC, 0),
            (ObstacleAvoidance.OFF, 1),
        ):
            await self.controls.update_settings(
                robot(odoa=2, ns=1), obstacle_avoidance=mode
            )
            desired = self.published("/name/rw-settings")["state"]["desired"]
            self.assertEqual(desired, {"odoaMode": code})
            self.assertIs(type(desired["odoaMode"]), int)
        settings = parse_settings(
            {"timestamp": 1, "state": {"reported": {"odoaMode": 19}}}
        )
        self.assertEqual(settings.obstacle_avoidance, 19)
        with self.assertRaises(TypeError):
            parse_settings(
                {"timestamp": 1, "state": {"reported": {"odoaMode": False}}}
            )

    async def test_avoidance_requires_robot_capability(self):
        for device in (robot(), robot(odoa=0)):
            with self.assertRaises(ValueError):
                await self.controls.update_settings(
                    device, obstacle_avoidance=ObstacleAvoidance.AUTOMATIC
                )
        self.publisher.publish.assert_not_awaited()

    async def test_tile_scan_is_independent_of_device_localization(self):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            device = robot(ns=ns, tileScan=1)
            for allowed in (True, False):
                await self.controls.update_settings(
                    device, tile_scan_allowed=allowed
                )
                desired = self.published(suffix)["state"]["desired"]
                self.assertEqual(set(desired), {"wTileScan"})
                self.assertIs(desired["wTileScan"], allowed)
        self.publisher.publish.reset_mock()
        cases: tuple[CapabilityFields, ...] = (
            {},
            {"tileScan": 0},
            {"tileScan": 2},
        )
        for features in cases:
            features.update(maps=3, wDevLoc=2, bleDevLoc=1)
            unsupported = robot(**features)
            with self.assertRaises(ValueError):
                await self.controls.update_settings(
                    unsupported,
                    tile_scan_allowed=True,
                    wifi_device_localization_allowed=True,
                )
        self.publisher.publish.assert_not_awaited()

    def test_tile_scan_only_reads_reported_switch(self):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {
                "reported": {"wTileScan": True},
                "desired": {"wTileScan": True},
            },
        }
        self.assertIsNone(parse_settings(snapshot).tile_scan_allowed)
        for value, expected in (
            (0, False),
            (2, True),
            (False, False),
            (True, True),
        ):
            snapshot["state"]["reported"]["tileScan"] = value
            self.assertIs(parse_settings(snapshot).tile_scan_allowed, expected)

    async def test_static_maps_support_upload_without_smart_map_learning(self):
        for maps in (1, 2, 4):
            device = robot("R980020", maps=maps)
            await self.controls.update_settings(
                device, map_upload_allowed=False
            )
            self.assertEqual(
                self.published(),
                {"state": {"desired": {"mapUploadAllowed": False}}},
            )
            with self.assertRaises(ValueError):
                await self.controls.update_settings(
                    device, map_learning_allowed=True
                )

    async def test_unknown_or_unsupported_map_settings_block_the_whole_patch(
        self,
    ):
        cases: tuple[tuple[CapabilityFields, RobotPreferences], ...] = (
            ({}, RobotPreferences(map_upload_allowed=False)),
            ({"maps": 0}, RobotPreferences(map_upload_allowed=True)),
            (
                {"maps": 3, "wDevLoc": 1},
                RobotPreferences(wifi_device_localization_allowed=True),
            ),
            (
                {"maps": 3, "wDevLoc": 2},
                RobotPreferences(
                    wifi_device_localization_allowed=True,
                    ble_device_localization_allowed=False,
                ),
            ),
            (
                {"maps": 3},
                RobotPreferences(
                    map_learning_allowed=True,
                    continuous_learning_allowed=False,
                ),
            ),
            (
                {"maps": 3, "pmaps": 6},
                RobotPreferences(continuous_learning_allowed=True),
            ),
        )
        for cap, changes in cases:
            with self.assertRaises(ValueError):
                await self.controls.update_settings(robot(**cap), **changes)
        self.publisher.publish.assert_not_awaited()

    async def test_device_localization_capabilities_are_independent_of_settings(
        self,
    ):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {
                "reported": {
                    "cap": {"maps": 3, "wDevLoc": 2, "bleDevLoc": 1},
                    "wDevLoc": 0,
                    "bleDevLoc": 1,
                },
                "desired": {"wDevLoc": True, "bleDevLoc": False},
            },
        }
        cap = parse_identity(snapshot).capabilities
        self.assertTrue(cap.supports_wifi_device_localization)
        self.assertTrue(cap.supports_ble_device_localization)
        settings = parse_settings(snapshot)
        self.assertIs(settings.wifi_device_localization_allowed, False)
        self.assertIs(settings.ble_device_localization_allowed, True)
        await self.controls.update_settings(
            robot(maps=3, wDevLoc=2, bleDevLoc=1),
            wifi_device_localization_allowed=True,
            ble_device_localization_allowed=False,
        )
        self.assertEqual(
            self.published(),
            {"state": {"desired": {"wDevLoc": True, "bleDevLoc": False}}},
        )

    def test_map_reports_use_numeric_switches_without_inheriting_desired_values(
        self,
    ):
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "mapUploadAllowed": 0,
                        "pmapLearningAllowed": 1,
                    },
                    "desired": {"mapUploadAllowed": True, "pmapCL": False},
                },
            }
        )
        self.assertIs(settings.map_upload_allowed, False)
        self.assertIs(settings.map_learning_allowed, True)
        self.assertIsNone(settings.continuous_learning_allowed)

    async def test_child_lock_uses_reported_support_and_only_writes_the_switch(
        self,
    ):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            device = robot(ns=ns)
            for enabled in (True, False):
                settings = parse_settings(
                    {
                        "timestamp": 1,
                        "state": {
                            "reported": {
                                "childLock": not enabled,
                                "schedHold": True,
                            },
                            "desired": {"childLock": enabled},
                        },
                    },
                    robot_id="unit",
                )
                await self.controls.set_child_lock(
                    device, settings, enabled=enabled
                )
                patch = self.published(suffix)
                self.assertEqual(
                    patch, {"state": {"desired": {"childLock": enabled}}}
                )
                self.assertIs(patch["state"]["desired"]["childLock"], enabled)
                self.assertIs(settings.child_lock, not enabled)

    async def test_child_lock_rejects_missing_foreign_and_malformed_values(
        self,
    ):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {}, "desired": {"childLock": True}},
        }
        missing = parse_settings(snapshot, robot_id="unit")
        self.assertIsNone(missing.child_lock)
        with self.assertRaises(ValueError):
            await self.controls.set_child_lock(robot(), missing, enabled=True)
        snapshot["state"]["reported"]["childLock"] = False
        with self.assertRaises(ValueError):
            await self.controls.set_child_lock(
                robot(),
                parse_settings(snapshot, robot_id="other"),
                enabled=True,
            )
        self.publisher.publish.assert_not_awaited()
        for invalid in (1, 0, "false", None):
            snapshot["state"]["reported"]["childLock"] = cast(
                "bool", cast("object", invalid)
            )
            self.assertRaises(TypeError, parse_settings, snapshot)

    async def test_schedule_hold_preserves_individual_switches_and_uses_reported_state(
        self,
    ):
        reported: ReportedFields = {
            "cleanSchedule2": [
                {
                    "enabled": enabled,
                    "type": 0,
                    "start": {"day": [2], "hour": hour, "min": 0},
                    "cmd": {"command": "start"},
                }
                for enabled, hour in ((True, 9), (False, 15))
            ]
        }
        schedule = parse_schedule(
            {"timestamp": 1, "state": {"reported": reported}}, robot_id="unit"
        )
        for sku, ns, suffix in (
            ("m610020", 0, ""),
            ("j710020", 1, "/name/rw-settings"),
        ):
            device = robot(sku, ns=ns, sched=1)
            for hold in (True, False):
                snapshot: ShadowSnapshot = {
                    "timestamp": 1,
                    "state": {"reported": {"schedHold": not hold}},
                }
                settings = parse_settings(snapshot, robot_id="unit")
                await self.controls.set_schedule_hold(
                    device, settings, on_hold=hold
                )
                patch = self.published(suffix)
                self.assertEqual(
                    patch, {"state": {"desired": {"schedHold": hold}}}
                )
                self.assertIs(patch["state"]["desired"]["schedHold"], hold)
                snapshot["state"]["desired"] = patch["state"]["desired"]
                pending = parse_settings(snapshot, robot_id="unit")
                self.assertIs(pending.schedule_on_hold, not hold)
                snapshot["state"]["reported"] = {"schedHold": hold}
                applied = parse_settings(snapshot, robot_id="unit")
                entries = present(schedule.entries)
                self.assertEqual(
                    schedule.active_entries(applied),
                    () if hold else (entries[0],),
                )
                self.assertEqual(
                    [item.enabled for item in entries], [True, False]
                )

    async def test_schedule_hold_needs_an_explicit_boolean_and_matching_report(
        self,
    ):
        device = robot(sched=1)
        snapshot: ShadowSnapshot = {"timestamp": 1, "state": {"reported": {}}}
        settings = parse_settings(snapshot, robot_id="unit")
        with self.assertRaises(ValueError):
            await self.controls.set_schedule_hold(
                device, settings, on_hold=True
            )
        snapshot["state"]["reported"]["schedHold"] = False
        other = parse_settings(snapshot, robot_id="other")
        with self.assertRaises(ValueError):
            await self.controls.set_schedule_hold(device, other, on_hold=True)
        self.publisher.publish.assert_not_awaited()

    def test_numeric_preferences_match_android_nonzero_conversion(self):
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "ecoCharge": 0,
                        "evacAllowed": 2,
                        "schedHold": -1,
                        "openOnly": 0.0,
                        "twoPass": 1,
                        "noAutoPasses": 1,
                        "binPause": 0,
                        "carpetBoost": 0.5,
                        "vacHigh": 0,
                    }
                },
            }
        )
        self.assertIs(settings.eco_charge, False)
        self.assertIs(settings.evacuation_allowed, True)
        self.assertIs(settings.schedule_on_hold, True)
        self.assertIs(settings.edge_cleaning, True)
        self.assertIs(settings.two_pass, True)
        self.assertIs(settings.automatic_passes_disabled, True)
        self.assertIs(settings.passes, CleaningPasses.DOUBLE)
        self.assertIs(settings.pause_on_full_bin, False)
        self.assertIs(settings.vacuum_power, VacuumPower.NORMAL)

    def test_charging_light_pattern_preserves_unknown_codes(self):
        settings = parse_settings(
            {"timestamp": 1, "state": {"reported": {"chrgLrPtrn": 73}}}
        )
        self.assertEqual(settings.charging_light_pattern, 73)
        with self.assertRaises(TypeError):
            parse_settings(
                {"timestamp": 1, "state": {"reported": {"chrgLrPtrn": False}}}
            )

    async def test_plate_report_alone_cannot_enable_combo_writes(self):
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {"reported": {"padWetness": {"padPlate": 1}}},
            },
            robot_id="unit",
        )
        for device in (
            robot("Y014020"),
            robot("Y051020", ppWetLvl=0),
            robot("Q012020", ppWetLvl=1),
            robot("Q051020", ppWetLvl=1),
        ):
            with self.subTest(sku=device.sku), self.assertRaises(ValueError):
                await self.controls.set_pad_wetness(
                    device, settings, PadWetness.WET
                )
        self.publisher.publish.assert_not_awaited()

    async def test_combo_plate_levels_use_capability_and_reported_layout(self):
        for sku, ns, suffix in (
            ("Y014020", 0, ""),
            ("y051020", 1, "/name/rw-settings"),
        ):
            device = robot(sku, ns=ns, ppWetLvl=1)
            snapshot: ShadowSnapshot = {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "sku": sku,
                        "cap": {"ppWetLvl": 1},
                        "padWetness": {"padPlate": 2},
                    }
                },
            }
            self.assertIs(
                parse_identity(
                    snapshot
                ).capabilities.supports_pad_plate_wetness,
                True,
            )
            settings = parse_settings(snapshot, robot_id="unit")
            self.assertEqual(
                settings.pad_wetness_options(device), tuple(PadWetness)
            )
            for level, code in (
                (PadWetness.DAMP, 1),
                (PadWetness.MODERATE, 2),
                (PadWetness.WET, 3),
            ):
                await self.controls.set_pad_wetness(device, settings, level)
                desired = self.published(suffix)["state"]["desired"]
                self.assertEqual(desired, {"padWetness": {"padPlate": code}})
                pad_wetness = desired["padWetness"]
                assert isinstance(pad_wetness, dict)
                self.assertIs(
                    type(cast("dict[str, object]", pad_wetness)["padPlate"]),
                    int,
                )
                snapshot["state"]["reported"].update(
                    cast("ReportedFields", cast("object", desired))
                )
                settings = parse_settings(snapshot, robot_id="unit")
                self.assertIs(settings.pad_plate_wetness, level)
                self.assertIsNone(settings.reusable_pad_wetness)

    def test_wetness_options_distinguish_absent_and_unsupported(self):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {"padWetness": {"padPlate": 1}}},
        }
        settings = parse_settings(snapshot, robot_id="unit")
        self.assertIsNone(settings.pad_wetness_options(robot("Y014020")))
        self.assertIsNone(
            settings.pad_wetness_options(robot("Y014020", ppWetLvl=-1))
        )
        self.assertEqual(
            settings.pad_wetness_options(robot("Y014020", ppWetLvl=0)), ()
        )
        self.assertEqual(
            settings.pad_wetness_options(robot("Q012020", ppWetLvl=1)), ()
        )
        self.assertEqual(
            settings.pad_wetness_options(robot("R111840")), tuple(PadWetness)
        )
        self.assertRaises(TypeError, robot, "Y014020", ppWetLvl=True)

    async def test_wetness_targets_the_reported_pad_layout(self):
        cases: tuple[tuple[str, PadWetnessFields, PadWetnessFields], ...] = (
            (
                "m610020",
                {"disposable": 1, "reusable": 3},
                {"disposable": 2, "reusable": 2},
            ),
            ("c710020", {"reusable": 1}, {"reusable": 2}),
            ("R111840", {"padPlate": 3}, {"padPlate": 2}),
        )
        for sku, previous, expected in cases:
            with self.subTest(sku=sku):
                current = parse_settings(
                    {
                        "timestamp": 1,
                        "state": {"reported": {"padWetness": previous}},
                    },
                    robot_id="unit",
                )
                await self.controls.set_pad_wetness(
                    robot(sku), current, PadWetness.MODERATE
                )
                self.assertEqual(
                    self.published(),
                    {"state": {"desired": {"padWetness": expected}}},
                )

    async def test_invalid_settings_do_not_publish(self):
        with self.assertRaises(ValueError):
            await self.controls.update_settings(
                robot(multiPass=3), passes=CleaningPasses.DOUBLE
            )
        with self.assertRaises(ValueError):
            await self.controls.update_settings(
                robot("R960020", carpetBoost=1), vacuum_power=VacuumPower.HIGH
            )
        self.assertRaises(
            ValueError, CleaningPreferences, passes=CleaningPasses.AUTO
        )
        cases: tuple[tuple[str, PadWetnessFields], ...] = (
            ("other", {"reusable": 1}),
            ("unit", {}),
            ("unit", {"padPlate": 1, "reusable": 1}),
        )
        for identity, previous in cases:
            current = parse_settings(
                {
                    "timestamp": 1,
                    "state": {"reported": {"padWetness": previous}},
                },
                robot_id=identity,
            )
            with self.assertRaises(ValueError):
                await self.controls.set_pad_wetness(
                    robot(), current, PadWetness.DAMP
                )
        self.publisher.publish.assert_not_called()

    async def test_readback_uses_robot_layout_and_only_reported_values(self):
        for ns, suffix in ((0, ""), (1, "/name/rw-settings")):
            topic = f"iot/things/unit/shadow{suffix}/get"
            response: Future[Response] = Future()
            response.set_result(
                Response(
                    topic + "/accepted",
                    b'{"timestamp":100,"state":{"reported":{"twoPass":false,"noAutoPasses":false,"openOnly":false,"carpetBoost":true,"vacHigh":false}}}',
                )
            )

            class Transport:
                def __init__(self, reply: Future[Response]) -> None:
                    self.reply: Future[Response] = reply
                    self.requests: list[RequestOptions] = []

                def make_request(
                    self, request: RequestOptions, /
                ) -> Future[Response]:
                    self.requests.append(request)
                    return self.reply

                def create_stream(
                    self, _options: StreamingOperationOptions, /
                ) -> Never:
                    raise AssertionError("A settings read must not subscribe")

            transport = Transport(response)
            settings = await ShadowClient(
                transport, iot_topic_prefix="iot"
            ).settings(robot(ns=ns))
            self.assertEqual(transport.requests[-1].publish_topic, topic)
            self.assertEqual(settings.robot_id, "unit")
            self.assertIs(settings.passes, CleaningPasses.AUTO)
            self.assertIs(settings.vacuum_power, VacuumPower.NORMAL)
            self.assertTrue(settings.edge_cleaning)
