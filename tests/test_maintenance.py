"""Constructed cases for Android CoreRobotHealthPart."""

import unittest
from datetime import UTC, datetime

from roombapy_cloud import PartLife
from roombapy_cloud.maintenance import (
    MaintenanceCatalogPart,
    PartCategory,
    PartCounterRecord,
    PartHealth,
    PartLocation,
    PartResetBy,
    PartUnit,
    parse_maintenance_parts,
    parse_maintenance_thresholds,
    parse_part_life,
)
from roombapy_cloud.missions import HistoryRecord, parse_mission_history
from roombapy_cloud.shadows import (
    MaintenanceFields,
    RunCounters,
    ShadowSnapshot,
    parse_robot_lifetime,
)
from tests.assertions import present
from tests.fixtures import MISSION


class Maintenance(unittest.TestCase):
    def test_v2_catalog_filters_incomplete_parts_and_placeholder_guides(self):
        item: MaintenanceCatalogPart = {
            "part_id": "1",
            "part_name": "Brush",
            "image": "brush.png",
            "guide_url": "https://support.example/brush",
        }
        (part,) = parse_maintenance_parts(
            {
                "parts": [
                    {**item, "part_name": ""},
                    {**item, "image": ""},
                    {**item, "guide_url": "TBD"},
                    {**item, "part_id": ""},
                    item,
                ]
            },
            robot_id="unit",
        )
        self.assertEqual(part.guide_url, "https://support.example/brush")

    def test_catalog_location_follows_classic_exact_dock_match(self):
        part: MaintenanceCatalogPart = {
            "part_name": "Filter",
            "image": "filter.png",
            "guide_url": "https://support.example/filter",
        }
        parts = parse_maintenance_parts(
            {
                "parts": [
                    {**part, "part_id": "1", "part_category": "dock"},
                    {**part, "part_id": "2", "part_category": "robot"},
                    {**part, "part_id": "3", "part_category": "Dock"},
                    {**part, "part_id": "4"},
                ]
            },
            robot_id="unit",
        )
        self.assertEqual(
            [p.location for p in parts],
            [
                PartLocation.DOCK,
                PartLocation.ROBOT,
                PartLocation.ROBOT,
                PartLocation.ROBOT,
            ],
        )

    def test_catalog_cannot_join_another_robots_counters(self):
        counters = parse_part_life(
            {
                "robot_id": "other",
                "parts": [
                    {"part_id": "1", "counter": 25, "count_type": "minutes"}
                ],
            }
        )
        with self.assertRaisesRegex(ValueError, "different robot"):
            parse_maintenance_parts(
                {"parts": []}, robot_id="unit", counters=counters
            )

    def test_legacy_category_thresholds_use_the_correct_part_and_counter(self):
        # Constructed from CloudMaintenanceParser and the legacy shadow records.
        runtime, distance = parse_maintenance_thresholds(
            {
                "maintenance": [
                    {
                        "categoryId": "bin",
                        "threshold": 2,
                        "thresholdUnit": "Runtime",
                    },
                    {
                        "categoryId": "extractor",
                        "threshold": 800,
                        "thresholdUnit": "Distance",
                    },
                ]
            }
        )
        self.assertEqual(
            (runtime.unit, runtime.limit), (PartUnit.MINUTES, 120)
        )
        self.assertEqual((distance.unit, distance.limit), (PartUnit.FEET, 800))
        record: MaintenanceFields = {
            "date": "2022-01-14",
            "runtime": 60,
            "distance": 0,
            "months": 0,
            "notified": False,
        }
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {
                "reported": {
                    "bbrun": {"hr": 2, "min": 30, "sqft": 561},
                    "preventativeMaintenance": {
                        "bin": record,
                        "extractor": {
                            **record,
                            "runtime": 150,
                            "distance": 99000,
                        },
                    },
                }
            },
        }
        lifetime = parse_robot_lifetime(snapshot)
        self.assertEqual(lifetime.estimated_distance_feet, 100000)
        self.assertEqual(
            present(lifetime.maintenance)[
                "extractor"
            ].estimated_feet_since_service,
            1000,
        )
        self.assertEqual(lifetime.maintenance_usage(runtime), 0.75)
        self.assertEqual(lifetime.maintenance_usage(distance), 1.25)

    def test_missing_and_rolled_back_distance_are_distinct_from_zero(self):
        (threshold,) = parse_maintenance_thresholds(
            {
                "maintenance": [
                    {
                        "categoryId": "bin",
                        "threshold": 100,
                        "thresholdUnit": "Distance",
                    }
                ]
            }
        )
        item: MaintenanceFields = {
            "date": "2020-01-01",
            "runtime": 10,
            "distance": 100000,
            "months": 0,
            "notified": False,
        }
        cases: tuple[tuple[RunCounters, int | None], ...] = (
            ({}, None),
            ({"sqft": 560}, None),
            ({"sqft": 561}, 0),
        )
        for totals, expected in cases:
            with self.subTest(totals=totals):
                lifetime = parse_robot_lifetime(
                    {
                        "timestamp": 0,
                        "state": {
                            "reported": {
                                "bbrun": totals,
                                "preventativeMaintenance": {"bin": item},
                            }
                        },
                    }
                )
                self.assertEqual(
                    lifetime.maintenance_usage(threshold), expected
                )

    def test_null_legacy_catalog_has_no_thresholds(self):
        self.assertEqual(
            parse_maintenance_thresholds({"maintenance": None}), []
        )

    def test_unusable_thresholds_do_not_imply_a_service_interval(self):
        self.assertEqual(
            parse_maintenance_thresholds(
                {
                    "maintenance": [
                        {"categoryId": "core"},
                        {
                            "categoryId": "extractor",
                            "threshold": 0,
                            "thresholdUnit": "Distance",
                        },
                        {
                            "categoryId": "brushes",
                            "threshold": 1,
                            "thresholdUnit": "future",
                        },
                    ]
                }
            ),
            [],
        )

    def test_mission_distance_uses_unscaled_square_feet(self):
        for sqft, expected in ((None, None), (0, 0), (561, 1000)):
            with self.subTest(sqft=sqft):
                record: HistoryRecord = {**MISSION, "nMssn": 1, "startTime": 0}
                if sqft is not None:
                    record["sqft"] = sqft
                (job,) = parse_mission_history([record])
                self.assertEqual(job.estimated_distance_feet, expected)

    def test_zero_remaining_and_missing_update_time(self):
        expired, active = parse_part_life(
            {
                "robot_id": "vacuum",
                "parts": [
                    {
                        "part_id": "46",
                        "counter": 100,
                        "counter_category": "replacement",
                        "count_type": "minutes",
                        "count_used": 120,
                        "count_remaining": 0,
                        "last_updated_ts": 1577880000,
                    },
                    {
                        "part_id": "48",
                        "counter": 25,
                        "counter_category": "replacement",
                        "count_type": "minutes",
                        "count_used": 30,
                        "count_remaining": 90,
                    },
                ],
            }
        )
        self.assertEqual(
            expired,
            PartLife(
                "vacuum",
                "46",
                "replacement",
                "minutes",
                120,
                0,
                datetime(2020, 1, 1, 12, tzinfo=UTC),
                100,
            ),
        )
        self.assertEqual(active.remaining, 90)
        self.assertIsNone(active.updated_at)

    def test_counts_can_be_unknown_independently(self):
        base: PartCounterRecord = {
            "part_id": "filter",
            "counter": 0,
            "counter_category": "replacement",
            "count_type": "minutes",
        }
        unused, exhausted, unknown = parse_part_life(
            {
                "robot_id": "robot",
                "parts": [
                    {**base, "count_used": 0, "minutes_remaining": 90},
                    {**base, "count_remaining": 0, "count_used": None},
                    {**base, "count_remaining": None},
                ],
            }
        )
        self.assertEqual((unused.used, unused.remaining), (0, None))
        self.assertEqual(unused.reported_minutes_remaining, 90)
        self.assertIsNone(exhausted.reported_minutes_remaining)
        self.assertEqual((exhausted.used, exhausted.remaining), (None, 0))
        self.assertEqual((unknown.used, unknown.remaining), (None, None))

    def test_empty_parts(self):
        self.assertEqual(
            parse_part_life({"robot_id": "vacuum", "parts": []}), []
        )

    def test_unit_codes_and_optional_metadata(self):
        expected = {
            "minutes": PartUnit.MINUTES,
            "missions": PartUnit.MISSIONS,
            "combo_missions": PartUnit.COMBO_MISSIONS,
            "evacs": PartUnit.EVACUATIONS,
            "battery": PartUnit.BATTERY,
            "pad_washes_used": PartUnit.PAD_WASHES,
        }
        for code, unit in expected.items():
            with self.subTest(code=code):
                (part,) = parse_part_life(
                    {
                        "parts": [
                            {
                                "part_id": "item",
                                "counter": 0,
                                "count_type": code,
                            }
                        ]
                    },
                    robot_id="robot",
                )
                self.assertIs(part.unit, unit)
                self.assertEqual(part.counter, 0)
                self.assertIsNone(part.reset_by)
                self.assertIsNone(part.category)

    def test_inconsistent_robot_id_rejected(self):
        with self.assertRaisesRegex(ValueError, "different robot"):
            parse_part_life({"robot_id": "other", "parts": []}, robot_id="mop")

    def test_dashboard_and_critical_indicator_have_different_boundaries(self):
        # Android RobotHealthViewModelImpl and RobotHealthUseCaseImpl::observeCriticalPart.
        for counter, health, critical in (
            (-1, PartHealth.UPDATING, False),
            (0, PartHealth.EXCELLENT, False),
            (50, PartHealth.EXCELLENT, False),
            (51, PartHealth.GOOD, False),
            (74, PartHealth.GOOD, False),
            (75, PartHealth.GOOD, True),
            (76, PartHealth.ALERT, True),
            (100, PartHealth.ALERT, True),
        ):
            with self.subTest(counter=counter):
                (part,) = parse_part_life(
                    {
                        "robot_id": "unit",
                        "parts": [
                            {
                                "part_id": "filter",
                                "counter": counter,
                                "count_type": "minutes",
                            }
                        ],
                    }
                )
                self.assertIs(part.health, health)
                self.assertIs(part.is_critical, critical)
                self.assertEqual(part.counter, counter)
                self.assertIsNone(part.remaining)
                self.assertIsNone(part.updated_at)

    def test_zero_remaining_and_epoch_are_independent_of_health(self):
        (part,) = parse_part_life(
            {
                "robot_id": "unit",
                "parts": [
                    {
                        "part_id": "brush",
                        "counter": -1,
                        "count_type": "missions",
                        "count_remaining": 0,
                        "last_updated_ts": 0,
                        "reset_by": "cloud",
                        "counter_category": "maintenance",
                    }
                ],
            }
        )
        self.assertIs(part.health, PartHealth.UPDATING)
        self.assertEqual(part.remaining, 0)
        self.assertEqual(part.updated_at, datetime(1970, 1, 1, tzinfo=UTC))
        self.assertIs(part.category, PartCategory.MAINTENANCE)
        self.assertIs(part.reset_by, PartResetBy.CLOUD)

    def test_future_part_metadata_is_preserved(self):
        (part,) = parse_part_life(
            {
                "robot_id": "unit",
                "parts": [
                    {
                        "part_id": "example",
                        "counter": 81,
                        "count_type": "future-unit",
                        "counter_category": "future-category",
                        "reset_by": "future-source",
                    }
                ],
            }
        )
        self.assertEqual(part.unit, "future-unit")
        self.assertEqual(part.category, "future-category")
        self.assertEqual(part.reset_by, "future-source")

    def test_boolean_is_not_a_health_counter(self):
        with self.assertRaisesRegex(TypeError, "integer part counter"):
            parse_part_life(
                {
                    "robot_id": "unit",
                    "parts": [
                        {
                            "part_id": "item",
                            "counter": False,
                            "count_type": "minutes",
                        }
                    ],
                }
            )
