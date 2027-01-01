"""Offline totals retain coverage and use caller-selected dates."""

import unittest
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from roombapy_cloud import (
    MissionHistorySummary,
    MissionOutcome,
    summarize_missions_by_day,
)
from roombapy_cloud.mission_history_summary import ReportedRate, ReportedTotal
from roombapy_cloud.missions import parse_mission_history
from tests.fixtures import MISSION


class MissionSummaries(unittest.TestCase):
    def test_coverage_outcomes_intervals_and_zero_measurements(self) -> None:
        missions = parse_mission_history(
            [
                {
                    **MISSION,
                    "done": "ok",
                    "nMssn": 1,
                    "runM": 12,
                    "durationM": 14,
                    "sqft": 120,
                    "dirt": 3,
                    "evacs": 0,
                    "pauseM": 2,
                    "timeline": {
                        "finEvents": [
                            {"ts": 0, "ets": 4, "type": "travel"},
                            {"ts": 2, "ets": 8, "type": "travel"},
                        ]
                    },
                },
                {
                    **MISSION,
                    "runM": 0,
                    "nMssn": 2,
                    "sqft": 0,
                    "chrgM": 0,
                    "timeline": {"finEvents": []},
                },
                {**MISSION, "nMssn": 3, "done": "future"},
            ]
        )
        result = MissionHistorySummary.from_missions(iter(missions))
        self.assertEqual(result.report_count, 3)
        self.assertEqual(result.missing_timelines, 1)
        self.assertEqual(result.completed_count, 1)
        self.assertEqual(
            result.outcomes,
            {
                MissionOutcome.COMPLETED: 1,
                MissionOutcome.CANCELLED: 1,
                MissionOutcome.UNKNOWN: 1,
            },
        )
        self.assertEqual(result.unknown_outcomes, {"future": 1})
        self.assertEqual(result.cleaning_minutes, ReportedTotal(12, 3))
        self.assertEqual(
            result.reported_duration_minutes, ReportedTotal(14, 3)
        )
        self.assertEqual(result.area_sqft, ReportedTotal(120, 2))
        self.assertEqual(result.dirt_events, ReportedTotal(3, 1))
        self.assertEqual(result.evacuations, ReportedTotal(0, 1))
        self.assertEqual(result.paused_minutes, ReportedTotal(2, 1))
        self.assertEqual(result.charging_minutes, ReportedTotal(0, 1))
        self.assertEqual(result.recharges, ReportedTotal(None, 0))
        self.assertEqual(
            result.travel_time, ReportedTotal(timedelta(seconds=8), 2)
        )
        self.assertEqual(result.net_visit_time, ReportedTotal(timedelta(), 2))

    def test_rates_pair_only_measurements_from_the_same_run(self) -> None:
        # Android base reports 229 and 231, San Marino 35 and 36, and a
        # constructed run without an area or recharge measurement.
        reports = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 229,
                    "runM": 89,
                    "sqft": 501,
                    "dirt": 0,
                    "chrgs": 1,
                    "wifiChannel": 11,
                },
                {
                    **MISSION,
                    "nMssn": 231,
                    "runM": 47,
                    "sqft": 293,
                    "dirt": 1,
                    "chrgs": 0,
                    "wifiChannel": 11,
                },
                {
                    **MISSION,
                    "nMssn": 35,
                    "runM": 27,
                    "sqft": 178,
                    "chrgs": 0,
                    "wifiChannel": 11,
                },
                {
                    **MISSION,
                    "nMssn": 36,
                    "runM": 0,
                    "sqft": 0,
                    "chrgs": 0,
                    "wifiChannel": 11,
                },
                {**MISSION, "runM": 10, "dirt": 2, "wifiChannel": 0},
                MISSION,
            ]
        )
        result = MissionHistorySummary.from_missions(reports)
        self.assertEqual(
            result.sqft_per_cleaning_minute, ReportedRate(972, 163, 3)
        )
        self.assertEqual(result.dirt_events_per_sqft, ReportedRate(1, 794, 2))
        self.assertEqual(result.recharged_fraction.value, 0.25)
        self.assertEqual(result.recharged_fraction.report_count, 4)
        self.assertEqual(result.wifi_channel_counts, {11: 4, 0: 1, None: 1})

    def test_completion_status_keeps_reported_outcomes(self) -> None:
        # Simulator runs 191 and 34 plus Classic's inc precedence case.
        reports = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 191,
                    "done": "stuck",
                    "done_raw": "stuck",
                    "pauseId": 48,
                },
                {
                    **MISSION,
                    "nMssn": 34,
                    "done": "stuck",
                    "done_raw": "stuck",
                    "pauseId": 42,
                },
                {
                    **MISSION,
                    "nMssn": 1,
                    "done": "inc",
                    "done_raw": "inc",
                    "pauseId": 42,
                },
            ]
        )
        result = MissionHistorySummary.from_missions(reports)
        self.assertEqual(
            result.outcomes,
            {MissionOutcome.STUCK: 2, MissionOutcome.INCOMPLETE: 1},
        )
        self.assertEqual(
            result.completion_statuses,
            {
                MissionOutcome.INCOMPLETE: 2,
                MissionOutcome.INCOMPLETE_CAN_RETURN: 1,
            },
        )

    def test_daily_groups_local_start_and_unknown_start(self) -> None:
        before = int(datetime(2026, 1, 2, 7, 59, tzinfo=UTC).timestamp())
        after = before + 60
        missions = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": before,
                    "timestamp": after,
                },
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": after,
                    "timestamp": after,
                },
                {**MISSION, "nMssn": 3, "timestamp": after},
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": after,
                    "timestamp": after,
                },
            ],
            robot_id="unit",
        )
        groups = summarize_missions_by_day(
            missions, timezone=ZoneInfo("America/Los_Angeles")
        )
        self.assertEqual(
            {day: result.report_count for day, result in groups.items()},
            {date(2026, 1, 1): 1, date(2026, 1, 2): 2, None: 1},
        )

    def test_empty_history_is_not_a_zero_measurement(self) -> None:
        result = MissionHistorySummary.from_missions([])
        self.assertEqual(result.report_count, 0)
        self.assertIsNone(result.sqft_per_cleaning_minute.value)
        self.assertIsNone(result.dirt_events_per_sqft.value)
        self.assertIsNone(result.recharged_fraction.value)
        self.assertEqual(result.completed_count, 0)
        self.assertEqual(result.cleaning_minutes, ReportedTotal(None, 0))
        self.assertEqual(result.net_visit_time, ReportedTotal(None, 0))
