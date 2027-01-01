"""Constructed examples from Android Schedule and the Classic scheduler binaries."""

import unittest
from calendar import Day
from datetime import time
from typing import TYPE_CHECKING

from roombapy_cloud import CommandName, ScheduleType
from roombapy_cloud.shadows import (
    parse_schedule,
    parse_settings,
    parse_unnamed_shadow,
)
from tests.assertions import present

if TYPE_CHECKING:
    from roombapy_cloud.schedules import DailyScheduleFields


class Schedules(unittest.TestCase):
    def test_classic_schedule_editor_intervals(self) -> None:
        # CleanScheduleFormatImpl and CleanSchedule2FormatImpl intervalMinutes.
        self.assertEqual(ScheduleType.ONCE_DAILY.interval_minutes, 15)
        self.assertEqual(ScheduleType.MULTIPLE.interval_minutes, 1)
        self.assertEqual(ScheduleType.MULTIPLE_V2.interval_minutes, 1)
        self.assertEqual(ScheduleType.MULTIPLE_V3.interval_minutes, 1)

    def test_sunday_first_daily_schedule_preserves_disabled_times(self):
        daily: DailyScheduleFields = {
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
        snapshot = parse_unnamed_shadow(
            {
                "timestamp": 0,
                "state": {
                    "reported": {"cleanSchedule": daily, "schedHold": True}
                },
            }
        )
        entries = present(snapshot.schedule.entries)
        self.assertEqual(len(entries), 7)
        self.assertEqual(entries[0].days, {Day.SUNDAY})
        self.assertFalse(entries[0].enabled)
        self.assertEqual(entries[0].local_time, time(8, 15))
        self.assertTrue(entries[1].enabled)
        self.assertEqual(entries[1].local_time, time(0, 0))
        self.assertEqual(entries[-1].days, {Day.SATURDAY})
        self.assertEqual(entries[-1].local_time, time(23, 59))
        self.assertEqual(
            [e.command.name for e in entries],
            ["none", "clean", "quick", "start", "clean", "quick", "start"],
        )
        self.assertTrue(all(e.repeats_weekly for e in entries))
        self.assertTrue(snapshot.settings.schedule_on_hold)
        self.assertEqual(
            snapshot.schedule.active_entries(snapshot.settings), ()
        )
        unknown = parse_settings({"timestamp": 1, "state": {"reported": {}}})
        self.assertIsNone(snapshot.schedule.active_entries(unknown))

    def test_multiple_entries_preserve_days_and_one_time_frequency(self):
        schedule = parse_schedule(
            {
                "timestamp": 10,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "enabled": True,
                                "type": 0,
                                "start": {
                                    "day": [0, 2, 6],
                                    "hour": 9,
                                    "min": 30,
                                },
                                "cmd": {},
                            },
                            {
                                "enabled": False,
                                "type": 1,
                                "start": {"day": [2], "hour": 19, "min": 0},
                                "cmdStr": "{'command':'clean'}",
                            },
                        ]
                    }
                },
            }
        )
        recurring, once = present(schedule.entries)
        self.assertEqual(
            recurring.days, {Day.SUNDAY, Day.TUESDAY, Day.SATURDAY}
        )
        self.assertEqual(recurring.local_time, time(9, 30))
        self.assertTrue(recurring.enabled)
        self.assertTrue(recurring.repeats_weekly)
        self.assertIs(recurring.command.name, CommandName.START)
        self.assertEqual(once.days, {Day.TUESDAY})
        self.assertFalse(once.enabled)
        self.assertFalse(once.repeats_weekly)
        self.assertIs(once.command.name, CommandName.CLEAN)

    def test_missing_and_empty_schedules(self):
        self.assertIsNone(
            parse_schedule({"timestamp": 0, "state": {"reported": {}}}).entries
        )
        self.assertEqual(
            parse_schedule(
                {"timestamp": 0, "state": {"reported": {"cleanSchedule2": []}}}
            ).entries,
            (),
        )
