"""Constructed from Android 7.18.0 SyncedRobotsDataProvider and AssetCapabilitiesImpl."""

import unittest
from dataclasses import replace
from typing import cast

from roombapy_cloud import (
    AccountRobot,
    AmbiguousTargetError,
    CleaningPasses,
    OperatingMode,
    ScheduleType,
    resolve_robot,
)
from roombapy_cloud.account import (
    CapabilityFields,
    DigitalCapabilityFields,
    LoginPayload,
    read_inventory,
)
from roombapy_cloud.shadows import parse_identity
from roombapy_cloud.sku import SkuType


class AccountRobots(unittest.TestCase):
    def test_robot_name_resolution_requires_an_exact_unique_match(self):
        robots = read_inventory(
            {
                "robots": {
                    "a": {
                        "sku": "i710020",
                        "name": "Dust Bunny",
                        "password": "dummy",
                    },
                    "b": {
                        "sku": "i710020",
                        "name": " Dust Bunny ",
                        "password": "dummy",
                    },
                }
            }
        ).robots
        self.assertIs(resolve_robot(robots, " Dust Bunny "), robots[1])
        self.assertIs(resolve_robot(robots, "Dust Bunny"), robots[0])
        renamed = replace(robots[1], name=robots[0].name)
        with self.assertRaises(AmbiguousTargetError) as ambiguous:
            resolve_robot((robots[0], renamed), "Dust Bunny")
        self.assertEqual(ambiguous.exception.kind, "robot")
        self.assertEqual(ambiguous.exception.candidates, (robots[0], renamed))
        self.assertIs(ambiguous.exception.candidates[0], robots[0])
        self.assertIsInstance(ambiguous.exception.candidates[0], AccountRobot)

    def test_user_registration_certificate_flag_requires_a_json_bool(
        self,
    ) -> None:
        payload = cast(
            "LoginPayload",
            cast(
                "object",
                {
                    "robots": {
                        "a": {
                            "sku": "i710020",
                            "password": "dummy",
                            "user_cert": True,
                        },
                        "b": {
                            "sku": "i710020",
                            "password": "dummy",
                            "user_cert": False,
                        },
                        "c": {"sku": "i710020", "password": "dummy"},
                        "d": {
                            "sku": "i710020",
                            "password": "dummy",
                            "user_cert": "true",
                        },
                    }
                },
            ),
        )
        robots = read_inventory(payload).robots
        self.assertEqual(
            {robot.robot_id: robot.user_cert for robot in robots},
            {"a": True, "b": False, "c": False, "d": False},
        )

    def test_cleaning_roles_are_independent_of_teaming_and_mode_selection(
        self,
    ) -> None:
        for sku, vacuums, mops, mows in (
            ("r980020", True, False, False),
            ("e510020", True, False, False),
            ("i710020", True, False, False),
            ("m610820", False, True, False),
            ("b240", False, True, False),
            ("c710020", True, True, False),
            ("y010020", True, True, False),
            ("q010020", True, False, False),
            ("Q052020", True, False, False),
            ("Y054020", True, True, False),
            ("R111840", True, True, False),
            ("X085020", True, True, False),
            ("t721820", False, False, True),
        ):
            with self.subTest(sku=sku):
                (robot,) = read_inventory(
                    {"robots": {"unit": {"sku": sku, "password": "dummy"}}}
                ).robots
                self.assertIs(robot.supports_vacuuming, vacuums)
                self.assertIs(robot.supports_mopping, mops)
                self.assertIs(robot.supports_mowing, mows)

    def test_wichita_capabilities_from_login_and_shadow(self) -> None:
        # Classic default SKU and Wichita 1.6.0 handle_egress_cap.
        (robot,) = read_inventory(
            {
                "robots": {
                    "yard": {
                        "sku": "t721820",
                        "password": "dummy",
                        "cap": {"sched": 1},
                    }
                }
            }
        ).robots
        identity = parse_identity(
            {
                "timestamp": 1,
                "state": {"reported": {"sku": "t721820", "cap": {"sched": 1}}},
            }
        )
        self.assertIs(identity.sku_type, SkuType.WICHITA)
        for capabilities in (robot.capabilities, identity.capabilities):
            self.assertIs(capabilities.schedule_type, ScheduleType.MULTIPLE)
            self.assertIs(capabilities.supports_schedule_preferences, False)
            self.assertIs(capabilities.supports_dirt_count_without_map, False)

    def test_mapless_dirt_count_uses_the_product_sku(self) -> None:
        # Constructed sold-as override using Android Lewis and Atlantis SKUs.
        identity = parse_identity(
            {
                "timestamp": 1,
                "state": {
                    "reported": {"sku": "i710020", "soldAsSku": "R111840"}
                },
            }
        )
        self.assertIs(identity.sku_type, SkuType.LEWIS)
        self.assertIs(
            identity.capabilities.supports_dirt_count_without_map, False
        )

    def test_smart_clean_uses_the_digital_record_independently_of_cap(self):
        cases: tuple[
            tuple[DigitalCapabilityFields | None, bool | None], ...
        ] = (
            (None, None),
            ({"appVer": 0}, None),
            ({"smartClean": -1}, None),
            ({"smartClean": 0}, False),
            ({"smartClean": 1}, True),
            ({"smartClean": 2}, False),
        )
        for digital, expected in cases:
            with self.subTest(digital=digital):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": "c710020",
                                "digiCap": digital,
                                "password": "dummy",
                            }
                        }
                    }
                ).robots
                identity = parse_identity(
                    {
                        "timestamp": 1,
                        "state": {
                            "reported": {"sku": "c710020", "digiCap": digital}
                        },
                    }
                )
                self.assertIs(
                    robot.capabilities.supports_smart_clean, expected
                )
                self.assertIs(
                    identity.capabilities.supports_smart_clean, expected
                )

    def test_boolean_is_not_a_smart_clean_code(self):
        with self.assertRaises(TypeError):
            parse_identity(
                {
                    "timestamp": 1,
                    "state": {"reported": {"digiCap": {"smartClean": True}}},
                }
            )

    def test_multiple_devices_keep_their_own_deployment_and_capabilities(self):
        mop, vacuum = read_inventory(
            {
                "robots": {
                    "vacuum-test-id": {
                        "sku": "i710020",
                        "name": "Upstairs",
                        "password": "discard-me",
                        "softwareVer": "example-build",
                        "svcDeplId": "deployment-b",
                        "cap": {"ns": 1, "sched": 3},
                        "digiCap": {"appVer": 0},
                    },
                    "mop": {
                        "sku": "m610820",
                        "password": "discard-me",
                        "svcDeplId": "deployment-a",
                        "cap": {"ns": 0, "sched": 1},
                    },
                }
            }
        ).robots
        self.assertEqual(
            (mop.robot_id, vacuum.robot_id), ("mop", "vacuum-test-id")
        )
        self.assertEqual(
            (mop.deployment_id, vacuum.deployment_id),
            ("deployment-a", "deployment-b"),
        )
        self.assertIs(mop.sku_type, SkuType.SAN_MARINO)
        self.assertIs(vacuum.sku_type, SkuType.LEWIS)
        self.assertEqual(vacuum.software_version, "example-build")
        self.assertEqual(vacuum.name, "Upstairs")
        self.assertIsNone(mop.name)
        self.assertIsNone(mop.software_version)
        self.assertEqual(mop.local_password, "discard-me")
        self.assertEqual(vacuum.local_password, "discard-me")
        self.assertNotIn("discard-me", repr(vacuum))
        self.assertFalse(mop.capabilities.supports_named_shadows)
        self.assertTrue(vacuum.capabilities.supports_named_shadows)
        self.assertIs(mop.capabilities.schedule_type, ScheduleType.MULTIPLE)
        self.assertIs(
            vacuum.capabilities.schedule_type, ScheduleType.MULTIPLE_V3
        )
        self.assertIn("Upstairs", repr(vacuum))
        self.assertIn("vacuum-test-id", repr(vacuum))

    def test_schedule_formats_expose_multiple_start_support(self):
        cases: tuple[tuple[CapabilityFields | None, bool | None], ...] = (
            (None, None),
            ({}, False),
            ({"sched": -1}, False),
            ({"sched": 1}, True),
            ({"sched": 2}, True),
            ({"sched": 3}, True),
            ({"sched": 8}, None),
        )
        for cap, expected in cases:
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
            self.assertIs(
                robot.capabilities.supports_multiple_schedules, expected
            )

    def test_malformed_capabilities_cannot_enable_controls(self):
        for key, value in (("multiPass", True), ("mc", 2.0), ("gentle", "1")):
            with self.subTest(key=key), self.assertRaises(TypeError):
                parse_identity(
                    {
                        "timestamp": 1,
                        "state": {
                            "reported": {
                                "sku": "i710020",
                                "cap": cast(
                                    "CapabilityFields",
                                    cast("object", {key: value}),
                                ),
                            }
                        },
                    }
                )

    def test_pass_choices_distinguish_persistent_and_mission_settings(self):
        single = CleaningPasses.SINGLE
        double = CleaningPasses.DOUBLE
        auto = CleaningPasses.AUTO
        cases: tuple[
            tuple[
                str,
                CapabilityFields,
                tuple[CleaningPasses, ...] | None,
                tuple[CleaningPasses, ...] | None,
            ],
            ...,
        ] = (
            ("i710020", {}, None, None),
            ("i710020", {"multiPass": 0}, (), ()),
            ("i710020", {"multiPass": 1}, (single, double), (single, double)),
            (
                "i710020",
                {"multiPass": 2},
                (single, double, auto),
                (single, double),
            ),
            ("i710020", {"multiPass": 3}, (single, auto), ()),
            ("m610020", {"multiPass": 2}, (single, double, auto), ()),
            ("R980020", {}, (single, double), (single, double)),
        )
        for sku, cap, persistent, mission in cases:
            (robot,) = read_inventory(
                {
                    "robots": {
                        "unit": {"sku": sku, "password": "dummy", "cap": cap}
                    }
                }
            ).robots
            self.assertEqual(robot.cleaning_pass_options, persistent)
            self.assertEqual(robot.mission_pass_options, mission)

    def test_combo_mode_choices_are_command_values(self):
        vacuum = OperatingMode.VACUUMING
        mop = OperatingMode.MOPPING
        for modes, expected in (
            (None, None),
            (0, ()),
            (6, (vacuum, vacuum | mop)),
            (262, (vacuum, vacuum | mop, mop)),
        ):
            (robot,) = read_inventory(
                {
                    "robots": {
                        "unit": {
                            "sku": "c710020",
                            "password": "dummy",
                            "cap": {"maps": 3, "pmaps": 9, "oMode": modes},
                        }
                    }
                }
            ).robots
            self.assertEqual(robot.cleaning_mode_options, expected)

    def test_other_app_and_unusable_entries_are_skipped(self):
        (classic,) = read_inventory(
            {
                "robots": {
                    "other": {
                        "sku": "R980020",
                        "password": "dummy",
                        "cap": {},
                        "digiCap": {"appVer": 1},
                    },
                    "unknown": {
                        "sku": "unrecognized",
                        "password": "dummy",
                        "cap": {},
                    },
                    "empty": {"sku": "R980020", "password": "", "cap": {}},
                    "missing": {"sku": "R980020", "cap": {}},
                    "classic": {
                        "sku": "R980020",
                        "password": "dummy",
                        "cap": {},
                        "digiCap": {"appVer": -1},
                    },
                }
            }
        ).robots
        self.assertEqual(classic.robot_id, "classic")
        self.assertIs(
            classic.capabilities.schedule_type, ScheduleType.ONCE_DAILY
        )
        self.assertFalse(classic.capabilities.supports_named_shadows)
        self.assertTrue(classic.capabilities.supports_multi_language_ota)
        self.assertTrue(classic.capabilities.supports_remote_and_local_ota)
        self.assertIsNone(classic.capabilities.supports_language_selection)
        self.assertIsNone(classic.capabilities.supports_5ghz_provisioning)

    def test_capability_codes_are_not_boolean_flags(self):
        absent, multiple, unknown = read_inventory(
            {
                "robots": {
                    "a": {"sku": "s915820", "password": "dummy"},
                    "b": {
                        "sku": "s915820",
                        "password": "dummy",
                        "cap": {"sched": 2},
                    },
                    "c": {
                        "sku": "s915820",
                        "password": "dummy",
                        "cap": {"ns": 2, "sched": 8},
                    },
                }
            }
        ).robots
        self.assertIsNone(absent.capabilities.schedule_type)
        self.assertIs(
            multiple.capabilities.schedule_type, ScheduleType.MULTIPLE_V2
        )
        self.assertEqual(unknown.capabilities.schedule_type, 8)
        self.assertFalse(unknown.capabilities.supports_named_shadows)

    def test_empty_account(self):
        self.assertEqual(read_inventory({"robots": {}}).robots, ())

    def test_map_variants_are_independent_of_model_and_pmap_level(self):
        for code, expected in (
            (0, (False, False, False)),
            (1, (True, False, False)),
            (2, (True, True, False)),
            (3, (False, False, True)),
            (4, (False, True, False)),
        ):
            with self.subTest(code=code):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "r": {
                                "sku": "i515020",
                                "password": "dummy",
                                "cap": {"maps": code, "pmaps": 5},
                            }
                        }
                    }
                ).robots
                cap = robot.capabilities
                self.assertIs(cap.supports_map_upload, code != 0)
                self.assertEqual(
                    (
                        cap.supports_static_maps,
                        cap.supports_static_umf_maps,
                        cap.supports_persistent_maps,
                    ),
                    expected,
                )
        (unknown,) = read_inventory(
            {
                "robots": {
                    "r": {
                        "sku": "i610020",
                        "password": "dummy",
                        "cap": {"pmaps": 5},
                    }
                }
            }
        ).robots
        self.assertIsNone(unknown.capabilities.supports_persistent_maps)
        self.assertIsNone(unknown.capabilities.supports_map_upload)

    def test_guided_mapping_is_independent_of_reported_maps_and_teaming(self):
        # Constructed from the Android SKU predicates and capability record.
        for sku, maps, guided, persistent, teaming in (
            ("i115020", 1, False, False, False),
            ("I215020", 1, False, False, True),
            ("i515020", 3, True, True, True),
            ("I515020", None, True, None, True),
            ("i610020", 2, True, False, True),
            ("I610020", 3, True, True, True),
            ("Q012020", 3, False, True, True),
        ):
            with self.subTest(sku=sku, maps=maps):
                cap: CapabilityFields = {"team": 1}
                if maps is not None:
                    cap["maps"] = maps
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": sku,
                                "password": "dummy",
                                "cap": cast(
                                    "CapabilityFields", cast("object", cap)
                                ),
                            }
                        }
                    }
                ).robots
                self.assertIs(
                    robot.capabilities.supports_guided_mapping, guided
                )
                self.assertIs(
                    robot.capabilities.supports_persistent_maps, persistent
                )
                self.assertIs(robot.capabilities.supports_teaming, teaming)

    def test_wifi_heat_maps_require_series_900_and_firmware_2_4_4(self):
        for sku, version, expected in (
            ("r960020", "v2.4.3", False),
            ("r970020", "laredo+v2.4.4+release", True),
            ("R980020", "2.4.4", True),
            ("R980020", "2.5.0", True),
            ("R980020", "unknown", None),
            ("i710020", "3.0.0", False),
            ("i515020", None, False),
        ):
            with self.subTest(sku=sku, version=version):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": sku,
                                "password": "dummy",
                                "softwareVer": version,
                            }
                        }
                    }
                ).robots
                self.assertIs(
                    robot.capabilities.supports_wifi_heat_maps, expected
                )

    def test_lapis_bin_support_and_enablement_are_separate(self):
        for value, supported, enabled in (
            (None, None, None),
            (-1, None, None),
            (0, False, False),
            (1, True, False),
            (2, False, True),
            (3, True, True),
            (5, True, False),
        ):
            with self.subTest(value=value):
                cap: CapabilityFields = (
                    {} if value is None else {"addOnHw": value}
                )
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": "i515020",
                                "password": "dummy",
                                "cap": cap,
                            }
                        }
                    }
                ).robots
                self.assertIs(robot.capabilities.supports_lapis_bin, supported)
                self.assertIs(robot.capabilities.lapis_bin_enabled, enabled)

    def test_invalid_teaming_flag_does_not_enable_a_pair(self):
        with self.assertRaisesRegex(TypeError, "teaming"):
            read_inventory(
                {
                    "robots": {
                        "unit": {
                            "sku": "i515020",
                            "password": "dummy",
                            "cap": {"team": True},
                        }
                    }
                }
            )

    def test_device_localization_is_gated_by_map_and_radio_codes(self):
        cases: tuple[
            tuple[CapabilityFields, tuple[bool | None, bool | None]], ...
        ] = (
            ({"maps": 3, "wDevLoc": 2, "bleDevLoc": 1}, (True, True)),
            ({"maps": 3, "wDevLoc": 1, "bleDevLoc": 2}, (False, False)),
            ({"maps": 3, "wDevLoc": 2}, (True, None)),
            ({"maps": 3, "bleDevLoc": 1}, (None, True)),
            ({"maps": 3, "wDevLoc": 0, "bleDevLoc": 0}, (False, False)),
            ({"maps": 2, "wDevLoc": 2, "bleDevLoc": 1}, (False, False)),
            ({"wDevLoc": 2, "bleDevLoc": 1}, (None, None)),
        )
        for raw, expected in cases:
            with self.subTest(cap=raw):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": "i710020",
                                "password": "dummy",
                                "cap": raw,
                            }
                        }
                    }
                ).robots
                cap = robot.capabilities
                self.assertEqual(
                    (
                        cap.supports_wifi_device_localization,
                        cap.supports_ble_device_localization,
                    ),
                    expected,
                )

    def test_map_capability_codes_reject_boolean_aliases(self):
        for cap in (
            {"maps": True},
            {"maps": 3, "pmaps": True},
            {"maps": 3, "bleDevLoc": True},
            {"maps": 3, "wDevLoc": 2.0},
        ):
            with self.subTest(cap=cap), self.assertRaises(TypeError):
                read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": "i710020",
                                "password": "dummy",
                                "cap": cast(
                                    "CapabilityFields", cast("object", cap)
                                ),
                            }
                        }
                    }
                )

    def test_cleaning_teams_require_complementary_roles_and_device_support(
        self,
    ):
        # Constructed from Android's teaming SKU and vacuum/mop predicates.
        for first, second, flag, expected in (
            ("i610020", "m610020", 1, True),
            ("i710020", "m610020", 0, False),
            ("i710020", "m610020", None, None),
            ("i115020", "m610020", 1, False),
            ("i215020", "m610020", 1, True),
            ("r980020", "m610020", 1, True),
            ("r690020", "m610020", 1, False),
            ("s910020", "j910020", 1, False),
            ("m610020", "m615020", 1, False),
            ("c710020", "m610020", 1, True),
            ("c710020", "i510020", 1, True),
            ("q010020", "y010020", 1, True),
            ("c310020", "m610020", 1, False),
            ("a310020", "i710020", 1, False),
        ):
            with self.subTest(first=first, second=second, flag=flag):
                a, b = read_inventory(
                    {
                        "robots": {
                            "a": {
                                "sku": first,
                                "password": "dummy",
                                "cap": {} if flag is None else {"team": flag},
                            },
                            "b": {
                                "sku": second,
                                "password": "dummy",
                                "cap": {"team": 1},
                            },
                        }
                    }
                ).robots
                self.assertIs(a.can_team_with(b), expected)
                self.assertIs(b.can_team_with(a), expected)
                self.assertFalse(a.can_team_with(a))

    def test_very_low_power_mode_depends_on_region_and_series(self):
        cases: tuple[tuple[str, CapabilityFields, bool | None], ...] = (
            ("i710020", {"eco": 1}, True),
            ("i710020", {"eco": 0}, False),
            ("i710020", {}, None),
            ("i710060", {"eco": 1}, False),
            ("R980020", {}, True),
            ("r960020", {"eco": 0}, True),
            ("R980060", {"eco": 1}, False),
        )
        for sku, cap, expected in cases:
            with self.subTest(sku=sku, cap=cap):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": sku,
                                "password": "dummy",
                                "cap": cap,
                            }
                        }
                    }
                ).robots
                self.assertIs(
                    robot.capabilities.supports_very_low_power_mode, expected
                )

    def test_teaming_exceptions_and_dock_communication(self):
        for sku, version, team, expected in (
            ("i115020", "1.0.0", 1, False),
            ("i215020", "1.0.0", 1, True),
            ("i515020", "2.0.0", 0, False),
            ("R960020", "v1.9.9", 0, False),
            ("R980020", "v2.0.0", 0, True),
            ("R980020", "unknown", 0, None),
            ("R980020", "0.0.0", 0, None),
            ("R980020", "v2.0", 0, True),
            ("R960020", "laredo+v2.0.0+release+17", 0, True),
            ("R980020", "elpaso+1.9.9+release+2", 0, False),
            ("R980020", "2.0.0+we+19", 0, True),
            ("R980020", "v1.9.9", 1, True),
        ):
            with self.subTest(sku=sku, version=version):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "r": {
                                "sku": sku,
                                "softwareVer": version,
                                "password": "dummy",
                                "cap": {"team": team, "dockComm": 2},
                            }
                        }
                    }
                ).robots
                self.assertIs(robot.capabilities.supports_teaming, expected)
                self.assertTrue(robot.capabilities.supports_dock_communication)

    def test_persistent_map_features_by_profile(self):
        # Android _INIT_52 groups each capability by profile membership.
        for profile, expected in (
            (0, set[str]()),
            (1, {"keep_out"}),
            (2, {"keep_out"}),
            (3, {"keep_out", "zones", "order"}),
            (4, {"keep_out", "zones", "order", "learn"}),
            (5, {"keep_out", "zones", "order", "learn"}),
            (6, {"order", "one_map"}),
            (7, {"keep_out", "zones", "order", "learn", "tags"}),
            (8, {"keep_out", "zones", "order", "learn", "tags", "no_mop"}),
            (9, {"keep_out", "zones", "order", "learn", "tags", "no_mop"}),
            (10, {"keep_out", "zones", "order", "learn", "tags"}),
            (11, {"keep_out", "zones", "order", "learn", "tags", "no_mop"}),
            (12, {"keep_out", "zones", "order", "learn", "tags"}),
        ):
            with self.subTest(profile=profile):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "r": {
                                "sku": "i710020",
                                "password": "dummy",
                                "cap": {"maps": 3, "pmaps": profile},
                            }
                        }
                    }
                ).robots
                cap = robot.capabilities
                self.assertIs(
                    cap.supports_keep_out_zones, "keep_out" in expected
                )
                self.assertIs(cap.supports_clean_zones, "zones" in expected)
                self.assertIs(cap.supports_room_ordering, "order" in expected)
                self.assertIs(
                    cap.supports_continuous_learning, "learn" in expected
                )
                self.assertIs(cap.supports_area_tags, "tags" in expected)
                self.assertIs(cap.supports_no_mop_zones, "no_mop" in expected)
                self.assertIs(cap.limited_to_one_map, "one_map" in expected)

    def test_zone_support_requires_both_map_fields(self):
        cases: tuple[tuple[CapabilityFields, bool | None], ...] = (
            ({"maps": 3}, None),
            ({"pmaps": 5}, None),
            ({"maps": 2, "pmaps": 5}, False),
        )
        for cap, expected in cases:
            (robot,) = read_inventory(
                {
                    "robots": {
                        "r": {
                            "sku": "i710020",
                            "password": "dummy",
                            "cap": cap,
                        }
                    }
                }
            ).robots
            self.assertIs(robot.capabilities.supports_clean_zones, expected)

    def test_pad_controls_use_robot_capabilities_independent_of_dock(self):
        for wash, dry, expected in (
            (0, 1, (False, False, False, True)),
            (1, 0, (True, False, True, False)),
            (2, 2, (True, True, False, False)),
        ):
            (robot,) = read_inventory(
                {
                    "robots": {
                        "r": {
                            "sku": "X010020",
                            "password": "dummy",
                            "cap": {"pw": wash, "pd": dry},
                        }
                    }
                }
            ).robots
            cap = robot.capabilities
            self.assertEqual(
                (
                    cap.supports_pad_washing,
                    cap.supports_zone_based_pad_washing,
                    cap.supports_dirty_pad_pause,
                    cap.supports_pad_drying,
                ),
                expected,
            )

    def test_dock_end_now_is_independent_of_dock_communication(self):
        cases: tuple[tuple[CapabilityFields, bool | None], ...] = (
            ({"dockComm": 1}, None),
            ({"dPause": 0}, False),
            ({"dPause": 1}, True),
            ({"dPause": 2}, False),
        )
        for cap, expected in cases:
            (robot,) = read_inventory(
                {
                    "robots": {
                        "r": {
                            "sku": "i710020",
                            "password": "dummy",
                            "cap": cap,
                        }
                    }
                }
            ).robots
            self.assertIs(robot.capabilities.supports_dock_end_now, expected)

    def test_aws_firmware_check_preserves_account_eligibility(self):
        for sku, version, expected in (
            ("B240020", "3.0.0", False),
            ("R980020", "1.99.99", False),
            ("R980020", "v2.0.0", True),
            ("R980020", "2.0.0+we+15", True),
            ("i710020", "lewis+3.0.11+release+14", True),
            ("j715020", "sapphire+1.2.12+Firmware-Production+57", False),
            ("i710020", "0.0.0", None),
            ("i710020", None, None),
            ("i710020", "unrecognized", None),
        ):
            with self.subTest(sku=sku, version=version):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "unit": {
                                "sku": sku,
                                "password": "dummy",
                                "softwareVer": version,
                            }
                        }
                    }
                ).robots
                self.assertIs(
                    robot.capabilities.aws_compatible_firmware, expected
                )
                self.assertEqual(robot.software_version, version)

    def test_automatic_passes_version_fallback_requires_absent_capability_record(
        self,
    ):
        cases: tuple[tuple[str, CapabilityFields | None, bool], ...] = (
            ("1.5.1", None, False),
            ("1.5.2", None, True),
            ("2.1.0", {"multiPass": 1}, False),
            ("1.0.0", {"multiPass": 3}, True),
        )
        for version, cap, expected in cases:
            (robot,) = read_inventory(
                {
                    "robots": {
                        "unit": {
                            "sku": "R980020",
                            "password": "dummy",
                            "softwareVer": version,
                            "cap": cap,
                        }
                    }
                }
            ).robots
            self.assertIs(
                robot.capabilities.supports_automatic_passes, expected
            )
