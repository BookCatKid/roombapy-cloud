"""Constructed Classic gateway configurations and corresponding schedule shadows."""

import asyncio
import unittest
from calendar import Day
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, time, timedelta, timezone
from typing import override

from roombapy_cloud import TeamingTime, TeamingType
from roombapy_cloud.account import AccountRobot, parse_account_robots
from roombapy_cloud.commands import AreaType
from roombapy_cloud.missions import HistoryRecord, parse_mission_history
from roombapy_cloud.schedules import ScheduleRow
from roombapy_cloud.shadows import (
    CurrentState,
    MissionStatusFields,
    ReportedFields,
    ShadowSnapshot,
    parse_current_state,
    parse_schedule,
    parse_unnamed_shadow,
)
from roombapy_cloud.team_status import watch_pair
from roombapy_cloud.teaming import (
    TeamConfigurationRecord,
    TeamingDetail,
    TeamingFields,
    TeamingStatus,
    TeamMissionRecord,
    parse_teaming_configurations,
    parse_teaming_reports,
)
from tests.assertions import present
from tests.fixtures import MISSION, MISSION_STATUS


class Teaming(unittest.TestCase):
    def test_both_roles_and_multiple_scheduled_actions(self):
        scheduled: TeamConfigurationRecord = {
            "teaming_type": "scheduled",
            "scheduled_data": {
                "schedule": [
                    {
                        "team_id": "morning",
                        "cancelled": False,
                        "start": {"day": [0, 2], "hour": 0, "minute": 5},
                        "cmd": {
                            "command": "start",
                            "regions": [{"type": "rid", "region_id": "1"}],
                        },
                    },
                    {
                        "team_id": "later",
                        "cancelled": True,
                        "cmd": {"command": "start"},
                    },
                ]
            },
        }
        morning, later = parse_teaming_configurations(
            {
                "teaming": {
                    "secondary": [{**scheduled, "primary_robot_id": "vac"}]
                }
            },
            robot_id="mop",
        )
        self.assertEqual(
            [morning, later],
            parse_teaming_configurations(
                {
                    "teaming": {
                        "primary": [{**scheduled, "secondary_robot_id": "mop"}]
                    }
                },
                robot_id="vac",
            ),
        )
        self.assertEqual(
            (morning.primary_robot_id, morning.secondary_robot_id),
            ("vac", "mop"),
        )
        self.assertIs(morning.kind, TeamingType.SCHEDULED)
        self.assertEqual(morning.days, {Day.SUNDAY, Day.TUESDAY})
        self.assertEqual(morning.local_time, time(0, 5))
        self.assertEqual(
            present(morning.secondary_command.targets)[0].area_id, "1"
        )
        self.assertFalse(morning.cancelled)
        self.assertTrue(later.cancelled)
        self.assertIsNone(later.local_time)
        self.assertNotIn("morning", repr(morning))

        def row(team_id: str, enabled: bool) -> ScheduleRow:
            return {
                "type": 0,
                "enabled": enabled,
                "start": {"day": [2], "hour": 0, "min": 5},
                "cmd": {
                    "command": "start",
                    "params": {"team": {"team_id": team_id}},
                },
            }

        report: ShadowSnapshot = {
            "timestamp": 0,
            "state": {
                "reported": {
                    "cleanSchedule2": [
                        row("morning", True),
                        row("later", True),
                        row("morning", False),
                    ]
                }
            },
        }
        schedule = parse_schedule(report, robot_id="vac")
        a, b, c = present(schedule.entries)
        self.assertEqual(schedule.entries_for_team(morning), (a, c))
        self.assertEqual(schedule.entries_for_team(later), (b,))
        with self.assertRaises(ValueError):
            parse_schedule(report, robot_id="mop").entries_for_team(morning)

    def test_recurring_timing_preserves_explicit_and_omitted_codes(
        self,
    ) -> None:
        # Classic parseEverytimeTeamingSpecificData supplies InMission.
        for code in (None, "in_mission", "future"):
            row: TeamConfigurationRecord = {
                "secondary_robot_id": "mop",
                "teaming_type": "everytime",
                "everytime_data": {"cmd": {"command": "start"}},
            }
            if code is not None:
                row["everytime_data"]["teaming_time"] = code
            (action,) = parse_teaming_configurations(
                {"teaming": {"primary": [row]}}, robot_id="vac"
            )
            self.assertEqual(action.raw_timing, code)
            self.assertIs(
                action.timing,
                TeamingTime.UNKNOWN
                if code == "future"
                else TeamingTime.IN_MISSION,
            )

    def test_every_time_configuration_has_a_separate_enable_flag(self) -> None:
        (team,) = parse_teaming_configurations(
            {
                "teaming": {
                    "primary": [
                        {
                            "secondary_robot_id": "mop",
                            "teaming_type": "everytime",
                            "teaming_enable": "false",
                            "everytime_data": {
                                "cmd": {"command": "start"},
                                "teaming_time": "post_mission",
                                "triggers": [
                                    {
                                        "type": "rid",
                                        "rid": "3",
                                        "pmap_id": "floor",
                                    },
                                    {
                                        "type": "zid",
                                        "zid": "3",
                                        "pmap_id": "floor",
                                    },
                                    {
                                        "type": "rid",
                                        "rid": "3",
                                        "pmap_id": "other",
                                    },
                                ],
                            },
                        }
                    ]
                }
            },
            robot_id="vac",
        )
        self.assertIs(team.enabled, False)
        self.assertIsNone(team.cancelled)
        self.assertIsNone(team.team_id)
        self.assertIs(team.timing, TeamingTime.POST_MISSION)
        self.assertEqual(
            [(t.kind, t.area_id, t.map_id) for t in present(team.triggers)],
            [
                (AreaType.ROOM, "3", "floor"),
                (AreaType.ZONE, "3", "floor"),
                (AreaType.ROOM, "3", "other"),
            ],
        )
        self.assertNotIn("floor", repr(team))


class TeamWatch(unittest.IsolatedAsyncioTestCase):
    async def test_failure_or_cancellation_releases_both_streams(self):
        mop, vacuum = parse_account_robots(
            {
                "robots": {
                    "mop": {
                        "sku": "m610020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                    "vac": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                }
            }
        )
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                await self.check_shutdown(vacuum, mop, cancel)

    async def check_shutdown(
        self, vacuum: AccountRobot, mop: AccountRobot, cancel: bool
    ) -> None:
        closed: set[str] = set()
        waiting = asyncio.Event()
        fail = asyncio.Event()

        async def reports(
            robot: AccountRobot,
        ) -> AsyncGenerator[CurrentState, None]:
            try:
                yield parse_current_state(
                    {"timestamp": 3, "state": {"reported": {"batPct": 70}}},
                    robot_id=robot.robot_id,
                )
                if robot == vacuum:
                    waiting.set()
                    await asyncio.Event().wait()
                await fail.wait()
                raise ConnectionError("mop disconnected")
            finally:
                closed.add(robot.robot_id)

        async with asyncio.timeout(3):
            updates = watch_pair(vacuum, mop, reports(vacuum), reports(mop))
            await anext(updates)
            pending = asyncio.create_task(anext(updates))
            await waiting.wait()
            if cancel:
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            else:
                fail.set()
                with self.assertRaisesRegex(
                    ConnectionError, "mop disconnected"
                ):
                    await pending
            self.assertEqual(closed, {"mop", "vac"})


class LiveTeaming(unittest.TestCase):
    def test_primary_mission_check_needs_both_idle_cycle_and_clear_readiness(
        self,
    ):
        cases: tuple[tuple[MissionStatusFields, bool], ...] = (
            (
                {
                    **MISSION_STATUS,
                    "cycle": "none",
                    "notReady": 0,
                    "condNotReady": [1],
                },
                True,
            ),
            ({**MISSION_STATUS, "cycle": "none", "notReady": 16}, False),
            ({**MISSION_STATUS, "cycle": "dock", "notReady": 0}, False),
        )
        for status, expected in cases:
            with self.subTest(status=status):
                current = parse_current_state(
                    {
                        "timestamp": 5,
                        "state": {"reported": {"cleanMissionStatus": status}},
                    }
                )
                self.assertIs(
                    present(current.mission).ready_as_team_primary, expected
                )

    def test_in_progress_expires_after_five_whole_hours(self):
        # Classic718 TeamingStatusDeserializer and onTeamingStatusEvent.
        reported: ReportedFields = {
            "teaming": {
                "teamId": "private-team",
                "ts": 0,
                "state": "InProgress:PrimaryRunning",
            }
        }
        snapshot: ShadowSnapshot = {
            "timestamp": 18000,
            "state": {"reported": reported},
        }
        current = parse_unnamed_shadow(
            snapshot, robot_id="vacuum"
        ).current_state
        self.assertTrue(current.teaming_in_progress)
        event = present(current.teaming)
        self.assertEqual(event.team_id, "private-team")
        self.assertNotIn("private-team", repr(current))
        self.assertEqual(event.reported_at, datetime(1970, 1, 1, tzinfo=UTC))
        self.assertIs(event.details[0], TeamingDetail.PRIMARY_RUNNING)
        boundary = datetime(1970, 1, 1, 7, tzinfo=timezone(timedelta(hours=2)))
        self.assertTrue(
            event.in_progress_at(boundary + timedelta(microseconds=999999))
        )
        self.assertFalse(event.in_progress_at(boundary + timedelta(seconds=1)))
        with self.assertRaises(ValueError):
            event.in_progress_at(datetime(1970, 1, 1))
        stale = parse_current_state({**snapshot, "timestamp": 18001})
        self.assertIs(stale.teaming_in_progress, False)
        self.assertIs(present(stale.teaming).status, TeamingStatus.IN_PROGRESS)

    def test_omitted_time_unknown_state_and_finished_team(self):
        cases: tuple[tuple[TeamingFields, bool | None], ...] = (
            ({"state": "InProgress"}, None),
            ({"ts": 2}, None),
            ({"state": "Future:NewDetail", "ts": 1}, None),
            ({"state": "Success", "ts": 2}, False),
            ({"state": "Cancelled:PrimaryUserCancelled", "ts": 3}, False),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                state = parse_current_state(
                    {
                        "timestamp": 5,
                        "state": {"reported": {"teaming": fields}},
                    }
                )
                self.assertIs(state.teaming_in_progress, expected)
        missing = parse_current_state(
            {"timestamp": 1, "state": {"reported": {}}}
        )
        self.assertIsNone(missing.teaming)
        self.assertIsNone(missing.teaming_in_progress)

    def test_live_and_gateway_reports_share_status_and_detail_meanings(self):
        state = "Failure:PrimaryFailed:SecondaryNoComms"
        (report,) = parse_teaming_reports(
            {
                "report": [
                    {
                        "team_id": "pair",
                        "primary_robot_id": "unit",
                        "primary_nMssn": 4,
                        "teaming_state": state,
                    }
                ]
            }
        )
        current = parse_current_state(
            {
                "timestamp": 60,
                "state": {
                    "reported": {
                        "teaming": {
                            "teamId": "pair",
                            "state": state,
                            "ts": 50,
                        },
                    }
                },
            }
        )
        teaming = present(current.teaming)
        self.assertIs(teaming.status, TeamingStatus.FAILURE)
        self.assertIs(teaming.details[0], TeamingDetail.PRIMARY_FAILED)
        self.assertIs(report.details[1], TeamingDetail.SECONDARY_NO_COMMS)
        self.assertEqual(teaming.details, report.details)
        self.assertFalse(current.teaming_in_progress)

    def test_boolean_is_not_a_teaming_timestamp(self):
        with self.assertRaises(TypeError):
            parse_current_state(
                {
                    "timestamp": 2,
                    "state": {
                        "reported": {
                            "teaming": {"state": "InProgress", "ts": True},
                        }
                    },
                }
            )


class TeamingReports(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.row: TeamMissionRecord

    @override
    def setUp(self) -> None:
        self.row = {
            "team_id": "private-team",
            "primary_nMssn": 0,
            "primary_robot_id": "vacuum",
            "teaming_state": "Success",
        }

    def test_team_reports_attach_to_both_roles_by_robot_and_number(self):
        pair: TeamMissionRecord = {
            **self.row,
            "secondary_robot_id": "mop",
            "secondary_nMssn": 3,
        }
        reports = parse_teaming_reports(
            {
                "report": [
                    pair,
                    {
                        **self.row,
                        "team_id": "another",
                        "teaming_state": "Failure:PrimaryFailed",
                    },
                    {
                        **pair,
                        "primary_robot_id": "other",
                        "secondary_robot_id": "unrelated",
                    },
                    pair,
                ]
            }
        )
        rows: list[HistoryRecord] = [
            {**MISSION, "nMssn": 0, "startTime": 30},
            {**MISSION, "nMssn": 3, "startTime": 20},
            {**MISSION, "nMssn": 0, "startTime": 10},
        ]
        first, unrelated, repeated = parse_mission_history(
            rows, robot_id="vacuum", teaming_reports=iter(reports)
        )
        self.assertEqual(
            first.teaming_reports, (reports[0], reports[1], reports[3])
        )
        self.assertEqual(repeated.teaming_reports, first.teaming_reports)
        self.assertEqual(unrelated.teaming_reports, ())
        wrong_number, secondary, _ = parse_mission_history(
            rows, robot_id="mop", teaming_reports=reports
        )
        self.assertEqual(secondary.teaming_reports, (reports[0], reports[3]))
        self.assertEqual(wrong_number.teaming_reports, ())
        self.assertIsNone(secondary.linked_mission_id)
        self.assertEqual(
            reports[0].primary.matches([first, secondary, repeated]),
            (first, repeated),
        )

    def test_unavailable_and_empty_team_windows_are_distinct(self):
        rows: list[HistoryRecord] = [{**MISSION, "nMssn": 0, "startTime": 1}]
        (unavailable,) = parse_mission_history(rows, robot_id="unit")
        (empty,) = parse_mission_history(
            rows, robot_id="unit", teaming_reports=[]
        )
        self.assertIsNone(unavailable.teaming_reports)
        self.assertEqual(empty.teaming_reports, ())
        with self.assertRaisesRegex(ValueError, "robot ID"):
            parse_mission_history(
                rows,
                teaming_reports=parse_teaming_reports({"report": [self.row]}),
            )

    def test_mission_references_are_scoped_and_preserve_all_matches(self):
        (report,) = parse_teaming_reports(
            {
                "report": [
                    {
                        **self.row,
                        "secondary_robot_id": "mop",
                        "secondary_nMssn": 0,
                    }
                ]
            }
        )
        first, second = parse_mission_history(
            [
                {**MISSION, "nMssn": 0, "startTime": 2},
                {**MISSION, "nMssn": 0, "startTime": 1},
            ],
            robot_id="vacuum",
        )
        mop, unrelated = parse_mission_history(
            [
                {**MISSION, "nMssn": 0, "startTime": 4},
                {**MISSION, "nMssn": 1, "startTime": 3},
            ],
            robot_id="mop",
        )
        history = [first, mop, unrelated, second]
        self.assertIs(report.status, TeamingStatus.SUCCESS)
        self.assertEqual(
            report.primary.matches(iter(history)), (first, second)
        )
        self.assertEqual(present(report.secondary).matches(history), (mop,))
        self.assertNotIn("private-team", repr(report))
        self.assertNotIn("vacuum", repr(report))

    def test_missing_secondary_and_unknown_status_are_preserved(self) -> None:
        running, failed, unknown = parse_teaming_reports(
            {
                "report": [
                    {**self.row, "teaming_state": "InProgress:PrimaryRunning"},
                    {
                        **self.row,
                        "teaming_state": "Failure:PrimaryFailed:SecondaryNoComms",
                        "secondary_robot_id": "mop",
                        "secondary_nMssn": -1,
                    },
                    {**self.row, "teaming_state": "NewState:NewDetail"},
                ]
            }
        )
        self.assertIs(running.status, TeamingStatus.IN_PROGRESS)
        self.assertIsNone(running.secondary)
        self.assertIs(failed.status, TeamingStatus.FAILURE)
        self.assertEqual(failed.details, ("PrimaryFailed", "SecondaryNoComms"))
        self.assertIsNone(failed.secondary)
        self.assertIs(unknown.status, TeamingStatus.UNKNOWN)
        self.assertEqual(unknown.details, (TeamingDetail.UNKNOWN,))
        self.assertEqual(unknown.raw_state, "NewState:NewDetail")

    def test_invalid_primary_cannot_be_joined(self):
        self.assertEqual(parse_teaming_reports({"report": []}), [])
        cases: tuple[TeamMissionRecord, ...] = (
            {**self.row, "primary_nMssn": -1},
            {**self.row, "primary_robot_id": ""},
            {**self.row, "team_id": ""},
        )
        for row in cases:
            with self.assertRaises(ValueError):
                parse_teaming_reports({"report": [row]})
