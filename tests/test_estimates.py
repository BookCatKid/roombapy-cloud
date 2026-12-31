"""Constructed Classic gateway estimate variants."""

import unittest
from datetime import UTC, datetime
from typing import Unpack, cast, override

from roombapy_cloud import ObstacleAvoidance
from roombapy_cloud.commands import (
    AreaType,
    CommandParameters,
    CommandPayload,
    CommandRegion,
)
from roombapy_cloud.durations import EstimateConfidence
from roombapy_cloud.estimates import (
    TimeEstimate,
    TimeEstimateReport,
    TimeEstimateRow,
    parse_time_estimates,
)
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.missions import (
    MapVersionFields,
    TimelineEventFields,
    TimelineReport,
    parse_mission_timeline,
)
from roombapy_cloud.shadows import ReportedFields, parse_schedule
from tests.assertions import present


class TimeEstimates(unittest.TestCase):
    def test_room_estimate_matches_the_recorded_pass_overlap(self) -> None:
        # Android time estimates with constructed overlap variants.
        estimates = parse_time_estimates(
            {
                "robot_id": "unit",
                "pmaps": [
                    {
                        "pmap_id": "floor",
                        "regions": [
                            {
                                "region_id": "10",
                                "time_estimates": [
                                    {
                                        "unit": "minute",
                                        "estimate": minutes,
                                        "confidence": "PARTIAL_CONFIDENCE",
                                        "params": {"rankOverlap": overlap},
                                    }
                                    for overlap, minutes in (
                                        (15, 18),
                                        (67, 34),
                                    )
                                ],
                            }
                        ],
                    }
                ],
            },
            robot_id="unit",
        )
        command: CommandPayload = {
            "robot_id": "unit",
            "command": "start",
            "pmap_id": "floor",
            "regions": [
                {
                    "type": "rid",
                    "region_id": "10",
                    "params": {"rankOverlap": 67},
                }
            ],
        }
        (favorite,) = parse_favorites(
            [{"favorite_id": "detail", "commanddefs": [command]}]
        )
        self.assertEqual(favorite.estimated_minutes(estimates), 34)

    def test_rounding_precedes_conversion_and_zero_filtering(self):
        rows: list[TimeEstimateRow] = [
            {"unit": unit, "estimate": value, "confidence": "POOR_CONFIDENCE"}
            for unit, value in (
                ("minute", 0),
                ("minutes", 2.5),
                ("hour", 1),
                ("hours", 1.5),
                ("second", 29),
                ("seconds", 89.5),
            )
        ]
        estimates = parse_time_estimates(
            {"robot_id": "unit", "time_estimates": rows}, robot_id="unit"
        )
        self.assertEqual([e.minutes for e in estimates], [3, 60, 120, 0, 2])
        self.assertTrue(
            all(e.confidence is EstimateConfidence.POOR for e in estimates)
        )
        self.assertTrue(all(e.parameters is None for e in estimates))

    def test_room_and_zone_with_same_id_keep_all_variants(self):
        row: TimeEstimateRow = {
            "unit": "minute",
            "estimate": 4,
            "confidence": "future",
        }
        report: TimeEstimateReport = {
            "robot_id": "unit",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {
                            "region_id": "3",
                            "time_estimates": [
                                row,
                                {
                                    **row,
                                    "estimate": 7,
                                    "params": {"twoPass": True},
                                },
                            ],
                        }
                    ],
                    "zones": [
                        {
                            "zone_id": "3",
                            "time_estimates": [{**row, "estimate": 5}],
                        }
                    ],
                }
            ],
        }
        estimates = parse_time_estimates(report, robot_id="unit")
        self.assertEqual(
            [(e.area_type, e.area_id, e.minutes) for e in estimates],
            [
                (AreaType.ROOM, "3", 4),
                (AreaType.ROOM, "3", 7),
                (AreaType.ZONE, "3", 5),
            ],
        )
        self.assertEqual(estimates[0].confidence, "future")
        self.assertIs(present(estimates[1].parameters).two_pass, True)
        self.assertNotIn("floor", repr(estimates))


class RemainingCleaningTime(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.version: MapVersionFields
        self.room: TimelineEventFields
        self.zone: TimelineEventFields
        self.targets: list[CommandRegion]
        self.report: TimelineReport
        self.variants: list[TimeEstimateRow]
        self.zone_row: TimeEstimateRow
        self.estimates: TimeEstimateReport

    @override
    def setUp(self) -> None:
        self.version = {"pmapId": "floor", "pmapvId": "v"}
        self.room = {
            "type": "room",
            "ts": 100,
            "room": {**self.version, "rid": "3"},
        }
        self.zone = {
            "type": "zone",
            "ts": 800,
            "zone": {**self.version, "zid": "3"},
        }
        self.targets = [
            {"type": "rid", "region_id": "3", "params": {"twoPass": True}},
            {"type": "zid", "region_id": "3"},
        ]
        self.report = {
            "ver": "2.12.3",
            "nMssn": 4,
            "cmd": {
                "command": "start",
                "pmap_id": "floor",
                "user_pmapv_id": "edit",
                "regions": self.targets,
            },
            "event": [self.room],
            "finEvents": [],
        }
        row: TimeEstimateRow = {
            "unit": "minute",
            "estimate": 18,
            "confidence": "PARTIAL_CONFIDENCE",
            "params": {"noKOZ": 0, "twoPass": True},
        }
        self.variants = [
            row,
            {**row, "estimate": 34, "params": {"twoPass": True}},
            {**row, "estimate": 40, "params": {"twoPass": True}},
        ]
        self.zone_row = {
            "unit": "minute",
            "estimate": 5,
            "confidence": "GOOD_CONFIDENCE",
            "params": {},
        }
        self.estimates = {
            "robot_id": "unit",
            "pmaps": [
                {
                    "pmap_id": "floor",
                    "regions": [
                        {"region_id": "3", "time_estimates": self.variants}
                    ],
                    "zones": [
                        {"zone_id": "3", "time_estimates": [self.zone_row]}
                    ],
                }
            ],
        }

    def remaining(self, timestamp: int) -> int | None:
        timeline = parse_mission_timeline(self.report, robot_id="unit")
        estimates = parse_time_estimates(
            self.estimates, robot_id=self.estimates["robot_id"]
        )
        return timeline.remaining_cleaning_minutes(
            iter(estimates), at=datetime.fromtimestamp(timestamp, UTC)
        )

    def test_select_first_matching_variant_and_preserve_explicit_zero(self):
        self.assertEqual(self.remaining(159), 39)
        self.assertEqual(self.remaining(160), 38)
        target = self.targets[0]
        assert "params" in target
        target["params"]["noKOZ"] = 0
        self.assertEqual(self.remaining(160), 22)
        target["params"]["twoPass"] = False
        self.assertIsNone(self.remaining(160))

    def test_elapsed_excludes_completed_interruptions_and_active_pause(
        self,
    ) -> None:
        self.report["finEvents"] = [
            {"type": "charge", "ts": 135, "ets": 165},
            {"type": "evac", "ts": 140, "ets": 150},
            {"type": "travel", "ts": 80, "ets": 105},
        ]
        # Classic deducts 30 seconds charging, 10 evacuating and 5 traveling.
        for pause, expected in ((255, 38), (264, 38), (265, 37)):
            self.report["event"] = [{"type": "pause", "ts": pause}, self.room]
            self.assertEqual(self.remaining(400), expected)

    def test_estimate_deducts_bin_full_and_evacuation_independently(
        self,
    ) -> None:
        self.report["finEvents"] = [
            {"type": "binFull", "ts": 110, "ets": 170},
            {"type": "evac", "ts": 140, "ets": 160},
        ]
        self.assertEqual(self.remaining(219), 39)
        self.assertEqual(self.remaining(220), 39)
        self.assertEqual(self.remaining(240), 38)

    def test_only_finished_localization_reduces_elapsed_cleaning_time(self):
        event: TimelineEventFields = {
            "type": "reloc",
            "ts": 120,
            "reloc": {"pmapId": "floor"},
        }
        assert "event" in self.report
        self.report["event"].append(event)
        self.assertEqual(self.remaining(160), 38)
        self.report["event"].pop()
        self.report["finEvents"] = [{**event, "ets": 150}]
        self.assertEqual(self.remaining(189), 39)
        self.assertEqual(self.remaining(190), 38)

    def test_estimate_deducts_error_and_charge_independently(self) -> None:
        self.report["finEvents"] = [
            {"type": "error", "ts": 125, "ets": 205, "error": {"value": 24}},
            {"type": "charge", "ts": 185, "ets": 225},
        ]
        self.assertEqual(self.remaining(259), 39)
        self.assertEqual(self.remaining(260), 39)
        self.assertEqual(self.remaining(280), 38)

    def test_travel_counts_the_destination_once(self):
        self.report["event"] = [
            {
                "type": "travel",
                "ts": 50,
                "travel": {**self.version, "dest": "room", "rid": "3"},
            }
        ]
        self.assertEqual(self.remaining(160), 39)
        self.report["event"][0]["travel"] = {
            **self.version,
            "dest": "zone",
            "zid": "3",
        }
        self.assertEqual(self.remaining(160), 5)

    def test_zero_at_estimate_and_unknown_after_overrun_or_completion(self):
        self.report["event"] = [self.zone]
        self.assertEqual(self.remaining(1099), 1)
        self.assertEqual(self.remaining(1100), 0)
        self.assertIsNone(self.remaining(1160))
        self.report["event"] = [{"type": "fin", "ts": 1200}]
        self.assertIsNone(self.remaining(1200))

    def test_incomplete_or_unrelated_estimates_do_not_produce_partial_minutes(
        self,
    ):
        self.estimates["robot_id"] = "another"
        self.assertIsNone(self.remaining(100))
        self.estimates["robot_id"] = "unit"
        assert "pmaps" in self.estimates
        self.estimates["pmaps"][0]["pmap_id"] = "another"
        self.assertIsNone(self.remaining(100))
        self.estimates["pmaps"][0]["pmap_id"] = "floor"
        self.zone_row["params"] = cast(
            "CommandParameters", cast("object", {"unknownSetting": True})
        )
        self.assertIsNone(self.remaining(100))
        self.zone_row["params"] = {}
        self.zone_row.update(unit="second", estimate=10)
        self.assertIsNone(self.remaining(100))
        self.estimates["pmaps"][0]["zones"] = []
        self.assertIsNone(self.remaining(100))

    def test_requested_areas_must_align_with_the_robot_plan(self):
        assert "event" in self.report
        self.report["event"].append(
            {
                "type": "plan",
                "plan": {
                    **self.version,
                    "type": "clean",
                    "ordered": 1,
                    "upcoming": [
                        {"type": "rid", "rid": "3"},
                        {"type": "zid", "zid": "3"},
                        {"type": "rid", "rid": "3"},
                    ],
                },
            }
        )
        self.assertIsNone(self.remaining(100))
        self.targets.append(self.targets[0])
        self.assertEqual(self.remaining(100), 73)
        target = self.targets[0]
        assert "params" in target
        target["params"].update(
            cast(
                "CommandParameters",
                cast(
                    "object",
                    {
                        "padWetness": {
                            "disposable": 1,
                            "reusable": 2,
                            "future": 1,
                        }
                    },
                ),
            )
        )
        self.assertIsNone(self.remaining(100))

    def test_unknown_or_inconsistent_timing(self):
        self.assertIsNone(self.remaining(99))
        self.room.pop("ts")
        self.assertIsNone(self.remaining(160))
        with self.assertRaisesRegex(ValueError, "timezone"):
            parse_mission_timeline(
                self.report, robot_id="unit"
            ).remaining_cleaning_minutes([], at=datetime(2026, 1, 1))


class SavedCleaningEstimates(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.estimates: list[TimeEstimate]
        self.room: CommandRegion
        self.zone: CommandRegion

    @override
    def setUp(self) -> None:
        base: TimeEstimateRow = {
            "unit": "minute",
            "confidence": "GOOD_CONFIDENCE",
            "estimate": 80,
        }
        self.estimates = parse_time_estimates(
            {
                "robot_id": "unit",
                "time_estimates": [base],
                "pmaps": [
                    {
                        "pmap_id": "floor",
                        "time_estimates": [
                            {
                                **base,
                                "estimate": 48,
                                "params": {"twoPass": False},
                            },
                            {**base, "estimate": 65, "params": {}},
                            {**base, "estimate": 72},
                        ],
                        "regions": [
                            {
                                "region_id": "3",
                                "time_estimates": [
                                    {
                                        **base,
                                        "estimate": 17,
                                        "params": {"twoPass": True},
                                    }
                                ],
                            }
                        ],
                        "zones": [
                            {
                                "zone_id": "3",
                                "time_estimates": [{**base, "estimate": 6}],
                            }
                        ],
                    }
                ],
            },
            robot_id="unit",
        )
        self.room = {
            "region_id": "3",
            "type": "rid",
            "params": {"twoPass": True},
        }
        self.zone = {"region_id": "3", "type": "zid"}

    def saved(self, **options: Unpack[CommandPayload]):
        command: CommandPayload = {"command": "start", **options}
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "one",
                    "commanddefs": [{"robot_id": "unit", **command}],
                }
            ]
        )
        schedule = parse_schedule(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "type": 0,
                                "enabled": False,
                                "start": {"day": [1], "hour": 9, "min": 0},
                                "cmd": command,
                            }
                        ]
                    }
                },
            },
            robot_id="unit",
        )
        return favorite, present(schedule.entries)[0]

    def test_avoidance_overrides_are_scoped_to_the_requested_area(self):
        favorite, schedule = self.saved(
            pmap_id="floor",
            params={"odoaMode": 1},
            regions=[
                {**self.room, "params": {"odoaMode": 0}},
                {**self.zone, "params": {"odoaMode": 17}},
            ],
        )
        for command in (favorite.commands[0], schedule.command_details):
            self.assertIs(
                present(command.parameters).obstacle_avoidance,
                ObstacleAvoidance.OFF,
            )
            room, zone = present(command.targets)
            parameters = present(room.parameters)
            self.assertIs(
                parameters.obstacle_avoidance, ObstacleAvoidance.AUTOMATIC
            )
            self.assertFalse(parameters.has_unknown_options)
            parameters = present(zone.parameters)
            self.assertEqual(parameters.obstacle_avoidance, 17)
            self.assertTrue(parameters.has_unknown_options)

    def test_estimates_match_explicit_avoidance_without_inheriting_defaults(
        self,
    ):
        base: TimeEstimateRow = {
            "unit": "minute",
            "confidence": "GOOD_CONFIDENCE",
            "estimate": 30,
        }
        estimates = parse_time_estimates(
            {
                "robot_id": "unit",
                "time_estimates": [
                    {**base, "estimate": 30},
                    {**base, "estimate": 40, "params": {"odoaMode": 0}},
                    {**base, "estimate": 50, "params": {"odoaMode": 1}},
                    {**base, "estimate": 60, "params": {"odoaMode": 8}},
                ],
            },
            robot_id="unit",
        )
        cases: tuple[tuple[CommandParameters, int | None], ...] = (
            ({}, 30),
            ({"odoaMode": 0}, 40),
            ({"odoaMode": 1}, 50),
            ({"odoaMode": 8}, None),
        )
        for params, minutes in cases:
            for cleaning in self.saved(params=params):
                self.assertEqual(
                    cleaning.estimated_minutes(estimates), minutes
                )

    def test_full_cleaning_selects_matching_scope_and_command_parameters(self):
        cases: tuple[tuple[CommandPayload, int | None], ...] = (
            ({}, 80),
            ({"select_all": True, "pmap_id": "floor"}, 65),
            (
                {
                    "select_all": True,
                    "pmap_id": "floor",
                    "params": {"twoPass": False},
                },
                48,
            ),
            (
                {
                    "select_all": True,
                    "pmap_id": "floor",
                    "params": {"twoPass": True},
                },
                None,
            ),
            ({"pmap_id": "other"}, None),
            ({"select_all": False}, None),
            ({"command": "dock"}, None),
        )
        for options, expected in cases:
            with self.subTest(options=options):
                for cleaning in self.saved(**options):
                    self.assertEqual(
                        cleaning.estimated_minutes(iter(self.estimates)),
                        expected,
                    )

    def test_room_and_zone_sum_counts_repeated_targets_and_rejects_incomplete_matches(
        self,
    ):
        cases: tuple[tuple[list[CommandRegion], int | None], ...] = (
            ([self.room, self.zone, self.room], 40),
            ([self.room, {**self.zone, "region_id": "4"}], None),
            ([self.room, {**self.zone, "params": {"twoPass": False}}], None),
            ([], None),
        )
        for areas, expected in cases:
            with self.subTest(areas=areas):
                for cleaning in self.saved(pmap_id="floor", regions=areas):
                    self.assertEqual(
                        cleaning.estimated_minutes(self.estimates), expected
                    )

    def test_team_or_missing_robot_does_not_show_a_single_robot_estimate(self):
        (pair, unbound) = parse_favorites(
            [
                {
                    "favorite_id": "pair",
                    "commanddefs": [
                        {"command": "start", "robot_id": "unit"},
                        {"command": "start", "robot_id": "mop"},
                    ],
                },
                {
                    "favorite_id": "unbound",
                    "commanddefs": [{"command": "start"}],
                },
            ]
        )
        _, team = self.saved(
            pmap_id="floor",
            regions=[self.zone],
            params={"team": {"team_id": "pair"}},
        )
        favorite, other = self.saved(robot_id="mop")
        for item in (pair, unbound, team, favorite, other):
            self.assertIsNone(item.estimated_minutes(self.estimates))

    def test_legacy_daily_and_serialized_schedule_commands_use_reporting_robot(
        self,
    ):
        cases: tuple[ReportedFields, ...] = (
            {
                "cleanSchedule": {
                    "cycle": ["clean"] * 7,
                    "h": [8] * 7,
                    "m": [0] * 7,
                }
            },
            {
                "cleanSchedule2": [
                    {
                        "type": 0,
                        "enabled": True,
                        "start": {"day": [1], "hour": 9, "min": 0},
                        "cmdStr": "{'command':'start'}",
                    }
                ]
            },
        )
        for row in cases:
            for robot_id, expected in (
                ("unit", 80),
                ("other", None),
                (None, None),
            ):
                schedule = parse_schedule(
                    {"timestamp": 1, "state": {"reported": row}},
                    robot_id=robot_id,
                )
                self.assertEqual(
                    present(schedule.entries)[0].estimated_minutes(
                        self.estimates
                    ),
                    expected,
                )
