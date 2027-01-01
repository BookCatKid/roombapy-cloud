"""Robot-local schedule projections from constructed Classic shadow reports."""

import unittest
from datetime import UTC, datetime, timedelta, timezone

from roombapy_cloud.schedules import ScheduleRow
from roombapy_cloud.shadows import (
    OffsetEventFields,
    RobotSettings,
    ShadowSnapshot,
    parse_current_state,
    parse_schedule,
    parse_settings,
)
from tests.assertions import present


def scheduled(
    day: int,
    hour: int,
    minute: int,
    *,
    weekly: bool = True,
    enabled: bool = True,
) -> ScheduleRow:
    return {
        "enabled": enabled,
        "type": 0 if weekly else 1,
        "start": {"day": [day], "hour": hour, "min": minute},
        "cmd": {"command": "start"},
    }


def state(offset: int, *changes: tuple[datetime, int]):
    events: list[OffsetEventFields] = [{"dt": 0, "off": offset}]
    events.extend(
        OffsetEventFields(dt=int(at.timestamp()), off=minutes)
        for at, minutes in changes
    )
    return parse_current_state(
        {"timestamp": 0, "state": {"reported": {"tz": {"events": events}}}},
        robot_id="unit",
    )


def schedule(*entries: ScheduleRow):
    return parse_schedule(
        {
            "timestamp": 0,
            "state": {"reported": {"cleanSchedule2": list(entries)}},
        },
        robot_id="unit",
    )


class UpcomingCleanings(unittest.TestCase):
    settings: RobotSettings = parse_settings(
        {"timestamp": 0, "state": {"reported": {"schedHold": False}}},
        robot_id="unit",
    )

    def test_recurrence_is_independent_of_command_encoding(self) -> None:
        # Soho's weekday string command and a one-time object command.
        plan = schedule(
            {
                "enabled": True,
                "type": 0,
                "start": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 0},
                "cmdStr": "{'command':'start'}",
            },
            {
                "enabled": True,
                "type": 1,
                "start": {"day": [1], "hour": 12, "min": 0},
                "cmd": {"command": "start"},
            },
        )
        starts = present(
            plan.upcoming_cleanings(
                state(0),
                self.settings,
                after=datetime(2026, 1, 5, tzinfo=UTC),
                until=datetime(2026, 1, 13, tzinfo=UTC),
            )
        )
        self.assertEqual(
            [(s.starts_at.day, s.starts_at.hour) for s in starts],
            [(5, 9), (5, 12), (6, 9), (7, 9), (8, 9), (9, 9), (12, 9)],
        )

    def test_robot_week_rollover_uses_local_time_and_skips_disabled_entries(
        self,
    ) -> None:
        after = datetime(2026, 1, 3, 18, 29, 59, tzinfo=UTC)
        plan = schedule(
            scheduled(1, 7, 15),
            scheduled(0, 0, 0, weekly=False),
            scheduled(0, 0, 5, enabled=False),
        )
        starts = present(
            plan.upcoming_cleanings(state(330), self.settings, after=after)
        )
        self.assertEqual(
            [s.starts_at.isoformat() for s in starts],
            ["2026-01-04T00:00:00+05:30", "2026-01-05T07:15:00+05:30"],
        )
        self.assertFalse(starts[0].entry.repeats_weekly)
        self.assertTrue(starts[1].entry.repeats_weekly)

    def test_one_start_per_entry_excludes_the_current_minute(self) -> None:
        row = scheduled(1, 8, 0)
        row["start"]["day"] = [1, 3, 5]
        plan = schedule(row)
        after = datetime(2026, 1, 5, 9, tzinfo=timezone(timedelta(hours=1)))
        (next_start,) = present(
            plan.upcoming_cleanings(state(0), self.settings, after=after)
        )
        self.assertEqual(
            next_start.starts_at, datetime(2026, 1, 7, 8, tzinfo=UTC)
        )

    def test_spring_gap_skips_a_missing_wall_time(self) -> None:
        transition = datetime(2026, 3, 8, 7, tzinfo=UTC)
        clock = state(-300, (transition, -240))
        plan = schedule(scheduled(0, 2, 30), scheduled(0, 3, 0))
        starts = present(
            plan.upcoming_cleanings(
                clock, self.settings, after=transition - timedelta(hours=1)
            )
        )
        self.assertEqual(
            [s.starts_at.isoformat() for s in starts],
            ["2026-03-08T03:00:00-04:00", "2026-03-15T02:30:00-04:00"],
        )

    def test_fall_overlap_uses_the_next_actual_instant(self) -> None:
        transition = datetime(2026, 11, 1, 6, tzinfo=UTC)
        clock = state(-240, (transition, -300))
        plan = schedule(scheduled(0, 1, 30))
        for before, expected in ((45, -240), (10, -300)):
            (start,) = present(
                plan.upcoming_cleanings(
                    clock,
                    self.settings,
                    after=transition - timedelta(minutes=before),
                )
            )
            self.assertEqual(
                start.starts_at.utcoffset(), timedelta(minutes=expected)
            )
            self.assertEqual(start.starts_at.hour, 1)

    def test_window_respects_both_lewis_clock_transitions(self) -> None:
        # Lewis simulator offset events with Sunday starts across each change.
        clock = state(
            -240,
            (datetime.fromtimestamp(1572760801, UTC), -300),
            (datetime.fromtimestamp(1583650801, UTC), -240),
        )
        plan = schedule(scheduled(0, 1, 30), scheduled(0, 2, 30))
        for day, expected in (
            (
                datetime(2019, 11, 3, tzinfo=UTC),
                [
                    "2019-11-03T01:30:00-04:00",
                    "2019-11-03T01:30:00-05:00",
                    "2019-11-03T02:30:00-05:00",
                ],
            ),
            (
                datetime(2020, 3, 8, tzinfo=UTC),
                [
                    "2020-03-08T01:30:00-05:00",
                ],
            ),
        ):
            starts = present(
                plan.upcoming_cleanings(
                    clock,
                    self.settings,
                    after=day,
                    until=day + timedelta(days=1),
                )
            )
            self.assertEqual(
                [start.starts_at.isoformat() for start in starts], expected
            )

    def test_hold_empty_and_unknown_are_distinct(self) -> None:
        after = datetime(2026, 1, 1, tzinfo=UTC)
        unknown: ShadowSnapshot = {"timestamp": 0, "state": {"reported": {}}}
        missing_clock = parse_current_state(unknown, robot_id="unit")
        missing_hold = parse_settings(unknown, robot_id="unit")
        held = parse_settings(
            {"timestamp": 0, "state": {"reported": {"schedHold": True}}},
            robot_id="unit",
        )
        plan = schedule(scheduled(1, 10, 30))
        self.assertIsNone(
            plan.upcoming_cleanings(missing_clock, self.settings, after=after)
        )
        self.assertIsNone(
            plan.upcoming_cleanings(state(0), missing_hold, after=after)
        )
        self.assertEqual(
            plan.upcoming_cleanings(missing_clock, held, after=after), ()
        )
        self.assertEqual(
            schedule().upcoming_cleanings(
                missing_clock, missing_hold, after=after
            ),
            (),
        )
        with self.assertRaises(ValueError):
            plan.upcoming_cleanings(
                state(0), self.settings, after=after.replace(tzinfo=None)
            )
        with self.assertRaises(ValueError):
            plan.upcoming_cleanings(
                parse_current_state(unknown, robot_id="other"),
                self.settings,
                after=after,
            )
