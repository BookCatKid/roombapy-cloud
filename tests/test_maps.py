"""Constructed Classic map records for portable offline use."""

import unittest
from datetime import UTC, datetime
from typing import cast

from roombapy_cloud import (
    AmbiguousTargetError,
    CleaningPasses,
    CleaningPreferences,
    MapCreator,
    MapProcessingState,
    MapVersion,
    ObstacleSensitivity,
    OperatingMode,
    Room,
    RoomType,
    SmartMap,
    Zone,
    resolve_floor,
    resolve_room,
    resolve_zone,
)
from roombapy_cloud.durations import DurationEstimate, EstimateConfidence
from roombapy_cloud.estimates import TimeEstimateRow, parse_time_estimates
from roombapy_cloud.maps import (
    AreaObstacleAvoidance,
    MapDetailsRecord,
    MapEstimate,
    MapRecord,
    MapRoomRecord,
    RoomPolicyRecord,
    ZoneDetails,
    ZoneExtent,
    ZoneType,
    parse_smart_maps,
)
from tests.assertions import present


class SmartMaps(unittest.TestCase):
    def test_explicit_room_and_zone_with_duplicate_names(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "revision",
                    "active_pmapv_details": {
                        "regions": [
                            {"id": "1", "name": "Office"},
                            {"id": "2", "name": "Office"},
                        ],
                        "zones": [{"id": "1", "name": "Office"}],
                    },
                }
            ]
        )
        self.assertEqual(Room(floor, "2").name, "Office")
        self.assertEqual(floor.zone("Office").area_id, "1")
        self.assertIn("Office", repr(floor))
        self.assertIn("Office", repr(floor.zone("Office")))

    def test_floor_and_area_names_are_scoped_to_the_selected_robot_and_floor(
        self,
    ):
        # Constructed floors from the Classic map header and area records.
        first, second, other, sparse = parse_smart_maps(
            [
                {
                    "pmap_id": "a",
                    "active_pmapv_id": "1",
                    "robot_ids": ["vacuum"],
                    "active_pmapv_details": {
                        "map_header": {"name": "Main"},
                        "regions": [
                            {"id": "1", "name": "Kitchen"},
                            {"id": "2", "name": "Hall"},
                        ],
                        "zones": [{"id": "1", "name": "Table"}],
                    },
                },
                {
                    "pmap_id": "b",
                    "active_pmapv_id": "2",
                    "robot_ids": ["vacuum"],
                    "active_pmapv_details": {
                        "map_header": {"name": "Upper"},
                        "regions": [
                            {"id": "2", "name": "Kitchen"},
                            {"id": "3", "name": "Hall"},
                        ],
                        "zones": [{"id": "2", "name": "Table"}],
                    },
                },
                {
                    "pmap_id": "c",
                    "active_pmapv_id": "3",
                    "robot_ids": ["mop"],
                    "active_pmapv_details": {
                        "map_header": {"name": "Main"},
                        "regions": [{"id": "1", "name": "Den"}],
                    },
                },
                {"pmap_id": "d", "active_pmapv_id": "4", "robot_ids": ["mop"]},
            ]
        )
        maps = (first, second, other, sparse)
        with self.assertRaises(AmbiguousTargetError) as ambiguous_floor:
            resolve_floor(maps, "Main")
        self.assertEqual(ambiguous_floor.exception.kind, "floor")
        self.assertEqual(ambiguous_floor.exception.candidates, (first, other))
        self.assertIs(ambiguous_floor.exception.candidates[0], first)
        self.assertIsInstance(
            ambiguous_floor.exception.candidates[0], SmartMap
        )
        with self.assertRaises(AmbiguousTargetError) as ambiguous_room:
            resolve_room(maps, "Hall", robot_id="vacuum")
        self.assertEqual(ambiguous_room.exception.kind, "room")
        self.assertEqual(
            ambiguous_room.exception.candidates,
            (Room(first, "2"), Room(second, "3")),
        )
        self.assertIsInstance(ambiguous_room.exception.candidates[0], Room)
        with self.assertRaises(AmbiguousTargetError) as ambiguous_zone:
            resolve_zone(maps, "Table", robot_id="vacuum")
        self.assertEqual(ambiguous_zone.exception.kind, "zone")
        self.assertEqual(
            ambiguous_zone.exception.candidates,
            (Zone(first, "1"), Zone(second, "2")),
        )
        self.assertIsInstance(ambiguous_zone.exception.candidates[0], Zone)
        self.assertIs(resolve_floor(maps, "Main", robot_id="vacuum"), first)
        self.assertIs(resolve_floor(maps, "Upper", robot_id="vacuum"), second)
        self.assertIs(resolve_floor(maps, "Main", robot_id="mop"), other)
        self.assertEqual(
            resolve_room(maps, "Hall", floor=first, robot_id="vacuum"),
            Room(first, "2"),
        )
        self.assertEqual(
            resolve_room(maps, "Hall", floor="Upper", robot_id="vacuum"),
            Room(second, "3"),
        )
        self.assertEqual(
            resolve_room(maps, "Den", floor=other, robot_id="mop"),
            Room(other, "1"),
        )
        self.assertEqual(
            resolve_zone(maps, "Table", floor="Main", robot_id="vacuum"),
            Zone(first, "1"),
        )
        self.assertEqual(
            resolve_zone(maps, "Table", floor=second, robot_id="vacuum"),
            Zone(second, "2"),
        )

        preferences = CleaningPreferences(passes=CleaningPasses.DOUBLE)
        resolved = resolve_room(
            maps,
            "Hall",
            floor=second,
            preferences=preferences,
        )
        self.assertEqual(resolved, Room(second, "3", preferences=preferences))
        self.assertIs(resolved.preferences, preferences)
        self.assertEqual(
            resolve_room((sparse, second), "Hall", floor=second),
            Room(second, "3"),
        )

    def test_observations_and_cleaning_zones_keep_separate_object_links(self):
        details: MapDetailsRecord = {
            "observed_zones": [
                {
                    "id": "detected",
                    "extent_type": "future",
                    "quality": {"confidence": 0},
                    "related_objects": ["private-a", "private-b"],
                },
                {
                    "id": "other",
                    "extent_type": "rug",
                    "quality": {"confidence": 1},
                },
            ],
            "zones": [
                {"id": "detected", "name": "Desk", "related_objects": []}
            ],
        }
        row: MapRecord = {
            "pmap_id": "map",
            "active_pmapv_id": "revision",
            "active_pmapv_details": details,
        }
        (floor,) = parse_smart_maps([row])
        detected, other = present(floor.observed_zones)
        self.assertEqual(detected.extent, "future")
        self.assertEqual(detected.confidence, 0)
        self.assertEqual(
            detected.related_object_ids, ("private-a", "private-b")
        )
        self.assertIn("private-a", repr(floor))
        self.assertIn("detected", repr(detected))
        self.assertIs(other.extent, ZoneExtent.RUG)
        self.assertEqual(other.confidence, 1)
        self.assertIsNone(other.related_object_ids)
        self.assertEqual(
            present(floor.zone_details)["detected"].related_object_ids, ()
        )
        details["observed_zones"] = []
        self.assertEqual(parse_smart_maps([row])[0].observed_zones, ())
        del details["observed_zones"]
        self.assertIsNone(parse_smart_maps([row])[0].observed_zones)

    def test_room_policies_are_version_scoped_and_overrides_win_per_mode(self):
        def row(
            version: str, avoidance: int, disabled: int, overrides: int
        ) -> MapRecord:
            return {
                "pmap_id": "floor",
                "active_pmapv_id": version,
                "active_pmapv_details": {
                    "regions": [
                        {
                            "id": "3",
                            "name": "Hall",
                            "policies": {
                                "odoa_mode": avoidance,
                                "disabled_operating_modes": disabled,
                                "override_operating_modes": overrides,
                            },
                        },
                        {"id": "4", "name": "Bedroom"},
                    ],
                    "zones": [{"id": "3", "name": "Table"}],
                },
            }

        first, second, future = parse_smart_maps(
            [row("v1", 1, 6, 4), row("v2", 2, 6, 2), row("v3", 9, 1028, 0)]
        )
        self.assertEqual(set(present(first.room_policies)), {"3"})
        policy = present(first.room_policies)["3"]
        self.assertIs(
            policy.obstacle_avoidance, AreaObstacleAvoidance.DOCKS_ONLY
        )
        self.assertEqual(
            policy.disabled_modes,
            OperatingMode.MOPPING | OperatingMode.VACUUMING,
        )
        self.assertFalse(policy.vacuuming_allowed)
        self.assertTrue(policy.mopping_allowed)
        changed = present(second.room_policies)["3"]
        self.assertIs(
            changed.obstacle_avoidance, AreaObstacleAvoidance.DISABLED
        )
        self.assertTrue(changed.vacuuming_allowed)
        self.assertFalse(changed.mopping_allowed)
        unknown = present(future.room_policies)["3"]
        self.assertEqual(unknown.obstacle_avoidance, 9)
        self.assertEqual(int(unknown.disabled_modes), 1028)
        self.assertFalse(unknown.mopping_allowed)

    def test_area_policy_obstacle_sensitivities(self):
        # Constructed from the native UMF dictionary reader. Live map
        # policies can contain an explicitly empty sensitivity dictionary.
        values = {"robot_dock": 2, "cables": 0}
        policy: RoomPolicyRecord = {
            "odoa_mode": 0,
            "disabled_operating_modes": 0,
            "override_operating_modes": 0,
            "odoa_feats": values,
        }
        row: MapRecord = {
            "pmap_id": "floor",
            "active_pmapv_id": "revision",
            "active_pmapv_details": {
                "regions": [{"id": "3", "name": "Hall", "policies": policy}],
                "zones": [
                    {
                        "id": "3",
                        "name": "Table",
                        "policies": {**policy, "odoa_feats": {}},
                    }
                ],
            },
        }
        (floor,) = parse_smart_maps([row])
        values["robot_dock"] = 0
        self.assertEqual(
            present(floor.room_policies)["3"].obstacle_sensitivities,
            {
                "robot_dock": ObstacleSensitivity.MID,
                "cables": ObstacleSensitivity.OFF,
            },
        )
        self.assertEqual(
            present(floor.zone_policies)["3"].obstacle_sensitivities, {}
        )
        del policy["odoa_feats"]
        (floor,) = parse_smart_maps([row])
        self.assertIsNone(
            present(floor.room_policies)["3"].obstacle_sensitivities
        )

    def test_malformed_policy_cannot_look_like_an_unrestricted_room(self):
        policy: RoomPolicyRecord = {
            "odoa_mode": 0,
            "disabled_operating_modes": 0,
            "override_operating_modes": 0,
        }
        room: MapRoomRecord = {"id": "1", "name": "Office"}
        record: MapRecord = {
            "pmap_id": "map",
            "active_pmapv_id": "active",
            "active_pmapv_details": {"regions": [room]},
        }
        for change in (
            {"odoa_mode": False},
            {"disabled_operating_modes": -1},
            {"override_operating_modes": None},
        ):
            room["policies"] = cast(
                "RoomPolicyRecord", cast("object", {**policy, **change})
            )
            self.assertRaises(
                (TypeError, ValueError), parse_smart_maps, [record]
            )

    def test_learning_progress_and_setup_follow_the_active_version(self):
        # Ruby can report 101 and 102. Classic caps these for display.
        for progress, name, previous, adjusted, customized, ready in (
            (0, "", "", 0, False, False),
            (62, "", "", 62, False, False),
            (62, "Hall", "", 100, True, False),
            (62, "", "older", 100, True, True),
            (100, "", "", 100, False, True),
            (101, "", "", 100, False, True),
            (102, "Floor", "older", 100, True, False),
        ):
            with self.subTest(progress=progress, name=name, previous=previous):
                (floor,) = parse_smart_maps(
                    [
                        {
                            "pmap_id": "a",
                            "active_pmapv_id": "active",
                            "user_pmapv_id": "current",
                            "active_pmapv_details": {
                                "map_header": {
                                    "name": name,
                                    "learning_percentage": progress,
                                },
                                "active_pmapv": {
                                    "last_user_pmapv_id": previous
                                },
                            },
                        }
                    ]
                )
                self.assertEqual(floor.user_map_version_id, "current")
                self.assertEqual(floor.last_user_map_version_id, previous)
                self.assertEqual(floor.reported_learning_percent, progress)
                self.assertEqual(floor.adjusted_learning_percent, adjusted)
                self.assertIs(floor.is_customized, customized)
                self.assertIs(floor.is_ready_for_setup, ready)

    def test_missing_header_and_missing_percentage_have_distinct_app_defaults(
        self,
    ):
        row: MapRecord = {"pmap_id": "a", "active_pmapv_id": "active"}
        sparse, partial = parse_smart_maps(
            [
                row,
                {**row, "active_pmapv_details": {"map_header": {}}},
            ]
        )
        self.assertIsNone(sparse.reported_learning_percent)
        self.assertIsNone(partial.reported_learning_percent)
        self.assertEqual(sparse.adjusted_learning_percent, 100)
        self.assertEqual(partial.adjusted_learning_percent, 0)
        self.assertIsNone(sparse.created_at)
        self.assertIsNone(sparse.merged_map_ids)

    def test_list_and_revision_metadata_remain_independent(self) -> None:
        # Construct distinct references and unrecognized server labels.
        row: MapRecord = {
            "pmap_id": "floor",
            "active_pmapv_id": "active",
            "user_pmapv_id": "edited",
            "robot_pmapv_id": "learned",
            "visible": False,
            "active_pmapv_details": {
                "active_pmapv": {
                    "creator": "other",
                    "proc_state": "queued",
                    "create_time": 1642673707,
                    "last_user_ts": 1642500625,
                }
            },
        }
        (floor,) = parse_smart_maps([row])
        self.assertEqual(floor.version, MapVersion("floor", "active"))
        self.assertEqual(floor.user_map_version_id, "edited")
        self.assertEqual(floor.robot_map_version_id, "learned")
        self.assertIs(floor.visible, False)
        self.assertIsNone(floor.last_version_at)
        info = present(floor.active_revision)
        self.assertIsNone(info.map_id)
        self.assertIsNone(info.version_id)
        self.assertIs(info.creator, MapCreator.UNKNOWN)
        self.assertEqual(info.raw_creator, "other")
        self.assertIs(info.processing_state, MapProcessingState.UNKNOWN)
        self.assertEqual(info.raw_processing_state, "queued")
        self.assertEqual(
            info.created_at, datetime(2022, 1, 20, 10, 15, 7, tzinfo=UTC)
        )
        self.assertEqual(
            info.last_user_at, datetime(2022, 1, 18, 10, 10, 25, tzinfo=UTC)
        )

    def test_map_metadata_belongs_to_the_map_even_without_area_details(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "a",
                    "active_pmapv_id": "v",
                    "state": "future",
                    "create_time": 0,
                    "merged_pmap_ids": ["b", "c"],
                }
            ]
        )
        self.assertEqual(floor.state, "future")
        self.assertEqual(floor.created_at, datetime(1970, 1, 1, tzinfo=UTC))
        self.assertEqual(floor.merged_map_ids, ("b", "c"))
        self.assertIsNone(floor.rooms)

    def test_names_are_scoped_to_map_and_area_type(self):
        first, second = parse_smart_maps(
            [
                {
                    "pmap_id": "a",
                    "active_pmapv_id": "2",
                    "robot_ids": ["vacuum", "mop"],
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Kitchen"}],
                        "zones": [{"id": "3", "name": "Table"}],
                    },
                },
                {
                    "pmap_id": "b",
                    "active_pmapv_id": "1",
                    "robot_ids": ["vacuum"],
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Office"}],
                        "zones": [],
                    },
                },
            ]
        )
        self.assertEqual(first.version, MapVersion("a", "2"))
        self.assertEqual(first.robot_ids, ("vacuum", "mop"))
        self.assertEqual(present(first.rooms)["3"], "Kitchen")
        self.assertEqual(present(first.zones)["3"], "Table")
        self.assertEqual(second.version, MapVersion("b", "1"))
        self.assertEqual(present(second.rooms)["3"], "Office")
        self.assertEqual(second.zones, {})

    def test_classifications_share_ids_only_within_each_area_type(self):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "a",
                    "active_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [
                            {
                                "id": "1",
                                "name": "Office",
                                "region_type": "bedroom",
                            },
                            {
                                "id": "2",
                                "name": "Sun room",
                                "region_type": "sunRoom",
                            },
                            {
                                "id": "3",
                                "name": "Custom",
                                "region_type": "future",
                            },
                            {"id": "4", "name": "Other"},
                            {
                                "id": "5",
                                "name": "Unknown room",
                                "region_type": "unspecified",
                            },
                        ],
                        "zones": [
                            {
                                "id": "1",
                                "name": "Desk",
                                "zone_type": "furniture",
                                "extent_type": "unspecified",
                            },
                            {
                                "id": "2",
                                "name": "Custom",
                                "zone_type": "future",
                                "extent_type": "new_extent",
                            },
                            {"id": "3", "name": "Table"},
                        ],
                        "keepoutzones": [
                            {
                                "id": "1",
                                "name": "",
                                "keepoutzone_type": "unspecified",
                            }
                        ],
                    },
                }
            ]
        )
        self.assertEqual(present(floor.rooms)["1"], "Office")
        room_types = present(floor.room_types)
        self.assertIs(room_types["1"], RoomType.BEDROOM)
        self.assertIs(room_types["2"], RoomType.SUN_ROOM)
        self.assertIs(room_types["3"], RoomType.UNKNOWN)
        self.assertIsNone(room_types["4"])
        self.assertIs(room_types["5"], RoomType.UNSPECIFIED)
        zone_details = present(floor.zone_details)
        self.assertIs(zone_details["1"].category, ZoneType.FURNITURE)
        self.assertIs(zone_details["1"].extent, ZoneExtent.UNSPECIFIED)
        self.assertEqual(
            zone_details["2"], ZoneDetails("future", "new_extent")
        )
        self.assertEqual(zone_details["3"], ZoneDetails(None, None))
        self.assertEqual(
            present(floor.keep_out_zone_types)["1"], "unspecified"
        )

    def test_map_estimates_use_whole_minutes_after_rounding_the_input(self):
        row: DurationEstimate = {
            "confidence": "PARTIAL_CONFIDENCE",
            "unit": "seconds",
            "estimate": 89.5,
        }
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "a",
                    "active_pmapv_id": "v",
                    "time_estimates": [
                        {**row, "estimate": 1.5, "unit": "hours"}
                    ],
                    "active_pmapv_details": {
                        "regions": [
                            {
                                "id": "1",
                                "name": "Hall",
                                "time_estimates": [row],
                            }
                        ],
                        "zones": [
                            {
                                "id": "1",
                                "name": "Desk",
                                "time_estimates": [{**row, "estimate": 59.5}],
                            },
                            {
                                "id": "2",
                                "name": "Chair",
                                "time_estimates": [{**row, "estimate": 59}],
                            },
                        ],
                    },
                }
            ]
        )
        self.assertEqual(
            floor.estimate, MapEstimate(120, EstimateConfidence.PARTIAL)
        )
        self.assertEqual(present(floor.room_estimates)["1"].minutes, 1)
        zone_estimates = present(floor.zone_estimates)
        self.assertEqual(zone_estimates["1"].minutes, 1)
        self.assertEqual(zone_estimates["2"].minutes, 0)
        (gateway,) = parse_time_estimates(
            {
                "robot_id": "unit",
                "time_estimates": [cast("TimeEstimateRow", row)],
            },
            robot_id="unit",
        )
        self.assertEqual(gateway.minutes, 2)

    def test_map_estimates_do_not_select_one_of_multiple_variants(self):
        row: DurationEstimate = {
            "confidence": "GOOD_CONFIDENCE",
            "unit": "minute",
            "estimate": 3,
        }
        variants: tuple[list[DurationEstimate], ...] = (
            [],
            [row, {**row, "estimate": 6}],
            [{**row, "estimate": 0}],
            [{**row, "confidence": "unknown"}],
            [{**row, "unit": "days"}],
        )
        for rows in variants:
            with self.subTest(rows=rows):
                (floor,) = parse_smart_maps(
                    [
                        {
                            "pmap_id": "a",
                            "active_pmapv_id": "v",
                            "time_estimates": rows,
                            "active_pmapv_details": {
                                "regions": [
                                    {
                                        "id": "1",
                                        "name": "Hall",
                                        "time_estimates": rows,
                                    }
                                ],
                            },
                        }
                    ]
                )
                self.assertIsNone(floor.estimate)
                self.assertEqual(floor.room_estimates, {})
                self.assertIsNone(floor.zone_estimates)
                self.assertEqual(present(floor.rooms)["1"], "Hall")

    def test_duplicate_room_does_not_overwrite_another_name(self):
        with self.assertRaisesRegex(ValueError, "Duplicate ID"):
            parse_smart_maps(
                [
                    {
                        "pmap_id": "a",
                        "active_pmapv_id": "2",
                        "robot_ids": ["vacuum"],
                        "active_pmapv_details": {
                            "regions": [
                                {"id": "3", "name": "Kitchen"},
                                {"id": "3", "name": "Office"},
                            ],
                            "zones": [],
                        },
                    }
                ]
            )

    def test_empty_array(self):
        self.assertEqual(parse_smart_maps([]), [])

    def test_missing_details_and_distinct_area_types(self):
        # San Marino's simulator includes active versions without details.
        sparse, full = parse_smart_maps(
            [
                {"pmap_id": "upstairs", "active_pmapv_id": "a"},
                {
                    "pmap_id": "downstairs",
                    "active_pmapv_id": "b",
                    "active_pmapv_details": {
                        "map_header": {"name": "Downstairs"},
                        "regions": [{"id": "1", "name": "Hall"}],
                        "zones": [],
                        "keepoutzones": [{"id": "1", "name": "Steps"}],
                    },
                },
            ],
            robot_id="mop",
        )
        self.assertEqual(sparse.version, MapVersion("upstairs", "a"))
        self.assertIsNone(sparse.robot_ids)
        self.assertIsNone(sparse.rooms)
        self.assertIsNone(sparse.zones)
        self.assertIsNone(sparse.zone_details)
        self.assertIsNone(sparse.room_types)
        self.assertIsNone(sparse.room_policies)
        self.assertEqual(full.room_policies, {})
        self.assertEqual(sparse.requested_robot_id, "mop")
        self.assertEqual(present(full.rooms)["1"], "Hall")
        self.assertEqual(present(full.keep_out_zones)["1"], "Steps")
        self.assertEqual(full.name, "Downstairs")
        self.assertEqual(full.zones, {})
        self.assertEqual(full.zone_details, {})
        self.assertIsNone(present(full.room_types)["1"])
