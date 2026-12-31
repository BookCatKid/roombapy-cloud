"""Classic Android product selection and device-bound charging ring settings."""

import json
import unittest
from io import BytesIO
from pathlib import Path
from typing import NotRequired, TypedDict, cast
from zipfile import ZipFile

from roombapy_cloud import ChargingLightPattern
from roombapy_cloud.account import parse_account_robots
from roombapy_cloud.controls import ControlClient
from roombapy_cloud.lights import LightOption, LightSetting
from roombapy_cloud.profiles import product_profile_for_sku
from roombapy_cloud.shadows import (
    ReportedFields,
    ShadowSnapshot,
    parse_identity,
    parse_settings,
)
from tests.assertions import present
from tests.publisher import PublisherMock


class ProfileDisplay(TypedDict):
    values_rscids: list[str]


class ProfileSetting(TypedDict, total=False):
    type: str
    values: list[object]
    display_template: ProfileDisplay


class ProfilePreference(TypedDict):
    capability: str
    type: NotRequired[str]


class CapabilityCategory(TypedDict):
    id: str


class ProductCategory(CapabilityCategory):
    sku_families: list[str]


class CapabilityProfile(TypedDict):
    category: CapabilityCategory
    settings: list[ProfileSetting]


class ProductProfileRecord(TypedDict):
    category: ProductCategory
    settings: NotRequired[list[ProfileSetting]]
    cleaning_preferences: NotRequired[list[ProfilePreference]]


class ProfileDocument(TypedDict):
    format_version: str
    capability_profiles: list[CapabilityProfile]
    primary_profiles: list[ProductProfileRecord]
    secondary_profiles: list[ProductProfileRecord]


XAPK = (
    (Path(__file__).resolve().parents[1] / ".local/android/home.apk")
    .resolve()
    .with_name("home.xapk")
)


class ProductProfiles(unittest.TestCase):
    def test_first_matching_family_and_unknown_profile(self):
        for sku, expected in (
            ("q051020", "indus-series"),
            ("Q012020", "congo-series"),
            ("Y051020", "indus-combo-series"),
            ("y014020", "congo-combo-series"),
            ("i510020", "value-i-series-with-lapis"),
            ("4816446", "lapis-bin"),
            ("4826446", "aurora-dock"),
            ("4836446", "boulder-dock"),
        ):
            with self.subTest(sku=sku):
                self.assertEqual(
                    present(product_profile_for_sku(sku)).category_id, expected
                )
        self.assertIsNone(product_profile_for_sku("other-i710020"))
        self.assertIsNone(product_profile_for_sku(""))

    def test_missing_profile_and_missing_setting_are_distinct(self):
        first, second = parse_account_robots(
            {
                "robots": {
                    "a": {"sku": "T721820", "password": "dummy"},
                    "b": {"sku": "i410020", "password": "dummy"},
                }
            }
        )
        self.assertIsNone(first.charging_light_options)
        self.assertEqual(second.charging_light_options, ())
        self.assertTrue(present(second.product_profile).has_child_lock_setting)
        with self.assertRaises(ValueError):
            LightOption(
                LightSetting.DISPLAY,
                ChargingLightPattern.DOCKING_ONLY,
                robot_id="a",
            )

    @unittest.skipUnless(
        XAPK.is_file(), "Classic Android architecture split unavailable"
    )
    def test_all_sku_families_against_android_native_profiles(self):
        with (
            ZipFile(XAPK) as bundle,
            ZipFile(BytesIO(bundle.read("config.arm64_v8a.apk"))) as split,
        ):
            library = split.read("lib/arm64-v8a/libcore_jni.so")
        # _INIT_418 initializes ProductProfileService with a null-terminated JSON document.
        start = library.rindex(b"{", 0, library.index(b'"primary_profiles"'))
        doc = cast(
            "ProfileDocument",
            json.loads(library[start : library.index(b"\0", start)]),
        )
        self.assertEqual(doc["format_version"], "1.0.0")
        capabilities = {
            item["category"]["id"]: item["settings"]
            for item in doc["capability_profiles"]
        }
        for item in doc["primary_profiles"] + doc["secondary_profiles"]:
            category = item["category"]
            settings = {s.get("type"): s for s in item.get("settings", [])}
            suction: list[object] = []
            plate_wetness: list[object] = []
            for preference in item.get("cleaning_preferences", []):
                kind = preference.get("type")
                if kind in (
                    "suction_level",
                    "suction_level_4",
                    "pad_plate_wetness",
                ):
                    (definition,) = capabilities[preference["capability"]]
                    assert (
                        "type" in definition
                        and "type" in preference
                        and "values" in definition
                    )
                    self.assertEqual(definition["type"], preference["type"])
                    if kind == "pad_plate_wetness":
                        plate_wetness = definition["values"]
                    else:
                        suction = definition["values"]
            ring = settings.get("charge_lr_pattern")
            labels = {
                "lr_dock_charge_label": ChargingLightPattern.DOCKING_AND_CHARGING,
                "lr_dock_only_label": ChargingLightPattern.DOCKING_ONLY,
                "lr_none_label": ChargingLightPattern.NO_STATUS_LIGHTS,
            }
            for prefix in category["sku_families"]:
                with self.subTest(category=category["id"], prefix=prefix):
                    profile = present(
                        product_profile_for_sku(prefix.swapcase() + "0000")
                    )
                    self.assertEqual(profile.category_id, category["id"])
                    self.assertEqual(
                        [level.value for level in profile.suction_levels],
                        suction,
                    )
                    self.assertEqual(
                        [
                            level.value
                            for level in profile.pad_plate_wetness_levels
                        ],
                        plate_wetness,
                    )
                    self.assertEqual(
                        profile.has_child_lock_setting,
                        "child_lock" in settings,
                    )
                    if ring is None:
                        self.assertEqual(profile.charging_light_patterns, ())
                    else:
                        assert "values" in ring and "display_template" in ring
                        codes = ring["values"]
                        names = ring["display_template"]["values_rscids"]
                        self.assertEqual(
                            [p.value for p in profile.charging_light_patterns],
                            codes,
                        )
                        self.assertEqual(
                            profile.charging_light_patterns,
                            tuple(labels[name] for name in names),
                        )


class ProfileLightControl(unittest.IsolatedAsyncioTestCase):
    async def test_profile_and_report_are_both_required_for_named_patterns(
        self,
    ):
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        cases: tuple[tuple[str, ReportedFields], ...] = (
            ("i410020", {"chrgLrPtrn": 0}),
            ("T721820", {"chrgLrPtrn": 0}),
            ("i710020", {}),
        )
        for sku, reported in cases:
            (robot,) = parse_account_robots(
                {"robots": {"unit": {"sku": sku, "password": "dummy"}}}
            )
            settings = parse_settings(
                {"timestamp": 1, "state": {"reported": reported}},
                robot_id="unit",
            )
            with self.assertRaises(ValueError):
                await controls.set_light(
                    robot, settings, ChargingLightPattern.DOCKING_ONLY
                )
        publisher.publish.assert_not_awaited()

    async def test_select_light_from_account_and_confirm_with_report(self):
        (robot,) = parse_account_robots(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"ns": 1},
                    }
                }
            }
        )
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {"sku": "I710020", "chrgLrPtrn": 0}},
        }
        self.assertEqual(
            parse_identity(snapshot).product_profile, robot.product_profile
        )
        settings = parse_settings(snapshot, robot_id="unit")
        self.assertIs(
            settings.charging_light_pattern,
            ChargingLightPattern.DOCKING_AND_CHARGING,
        )
        self.assertEqual(
            robot.charging_light_options, tuple(ChargingLightPattern)
        )
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        await controls.set_light(
            robot, settings, ChargingLightPattern.NO_STATUS_LIGHTS
        )
        topic, payload = publisher.last.args
        self.assertEqual(
            topic, "$aws/things/unit/shadow/name/rw-settings/update"
        )
        self.assertEqual(
            json.loads(payload), {"state": {"desired": {"chrgLrPtrn": 2}}}
        )
        snapshot["state"]["reported"]["chrgLrPtrn"] = 2
        self.assertIs(
            parse_settings(snapshot).charging_light_pattern,
            ChargingLightPattern.NO_STATUS_LIGHTS,
        )
