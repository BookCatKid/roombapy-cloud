"""Constructed household responses from the Classic Android schedule providers."""

import json
import unittest
from calendar import Day
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, cast, override

import httpx2

from roombapy_cloud import (
    CloudResponseError,
    ScheduledDoNotDisturb,
    ScheduledSmartClean,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.households import (
    Household,
    HouseholdAsset,
    HouseholdRecord,
    HouseholdScheduleAction,
    HouseholdScheduleAssignment,
    HouseholdScheduleOptions,
    HouseholdScheduleReport,
    SmartCleanSchedule,
    parse_do_not_disturb_schedules,
    parse_households,
    parse_smart_clean_schedules,
)
from roombapy_cloud.shadows import (
    ReportedFields,
    ShadowSnapshot,
    parse_current_state,
)

if TYPE_CHECKING:
    from roombapy_cloud.schedules import ScheduleStart


class HouseholdSchedules(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.command: HouseholdScheduleAction
        self.options: HouseholdScheduleOptions
        self.report: HouseholdScheduleReport

    @override
    def setUp(self) -> None:
        self.command = {"favorite_id": "unresolved"}
        self.options = {
            "robot_id": "private-robot",
            "name": "private-routine",
            "enabled": False,
            "frequency": "ONCE",
            "start": {"hour": 0, "min": 0, "day": [0]},
            "commands": [self.command],
        }
        self.report = {
            "household_schedules": [
                {
                    "household_schedule_id": "private-group",
                    "schedules": [
                        {"schedule_id": "private-row", "options": self.options}
                    ],
                }
            ]
        }

    def test_account_preserves_multiple_memberships_and_empty_households(self):
        households: tuple[tuple[str, list[HouseholdAsset]], ...] = (
            ("one", [{"robot_id": "mop", "creation_timestamp": 1704067200}]),
            ("two", [{"robot_id": "mop"}]),
            ("three", []),
        )
        records: list[HouseholdRecord] = [
            {
                "household_id": key,
                "household_name": "Private home",
                "household_robots": members,
            }
            for key, members in households
        ]
        first, second, empty = parse_households(records)
        self.assertEqual(first.robot_ids, ("mop",))
        self.assertEqual(second.robot_ids, first.robot_ids)
        self.assertEqual(
            first.robot_record_created_at,
            {"mop": datetime(2024, 1, 1, tzinfo=UTC)},
        )
        self.assertEqual(second.robot_record_created_at, {})
        self.assertNotEqual(first.household_id, second.household_id)
        self.assertEqual(empty.robot_ids, ())
        self.assertIn("robot_ids=('mop',)", repr(first))
        self.assertIn("Private home", repr(first))
        self.assertEqual(parse_households([]), [])

    def test_one_time_midnight_and_missing_favorite(self):
        (item,) = parse_smart_clean_schedules(
            self.report, household_id="private-home"
        )
        self.assertFalse(item.enabled)
        self.assertFalse(item.repeats_weekly)
        self.assertEqual(item.local_time, time(0, 0))
        self.assertEqual(item.days, {Day.SUNDAY})
        self.assertEqual(item.name, "private-routine")
        self.assertIsNone(item.timebox_minutes)
        self.assertEqual(item.favorite_id, "unresolved")
        self.assertIsNone(item.favorite)
        self.assertIn("private", repr(item))
        self.assertIn("unresolved", repr(item))

    def test_weekly_timebox_and_order(self):
        self.options.update(
            enabled=True,
            frequency="WEEKLY",
            start={"hour": 23, "min": 59, "day": [6, 1, 0]},
        )
        self.command["params"] = {"timebox": 45}
        (item,) = parse_smart_clean_schedules(self.report, household_id="home")
        self.assertEqual(item.days, {Day.SUNDAY, Day.MONDAY, Day.SATURDAY})
        self.assertEqual(item.local_time, time(23, 59))
        self.assertTrue(item.repeats_weekly)
        self.assertTrue(item.enabled)
        self.assertEqual(item.timebox_minutes, 45)

    def test_other_household_actions_are_not_smart_clean(self):
        cases: tuple[list[HouseholdScheduleAction], ...] = (
            [],
            [
                cast(
                    "HouseholdScheduleAction",
                    cast("object", {"command": "start"}),
                )
            ],
            [self.command, self.command],
        )
        for commands in cases:
            self.options["commands"] = commands
            self.assertEqual(
                parse_smart_clean_schedules(self.report, household_id="home"),
                [],
            )

    def test_duplicate_favorites_cannot_silently_replace_a_link(self):
        favorites = parse_favorites([{"favorite_id": "unresolved"}] * 2)
        with self.assertRaisesRegex(ValueError, "Duplicate favorite"):
            parse_smart_clean_schedules(
                self.report, household_id="home", favorites=favorites
            )


class QuietPeriods(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.options: HouseholdScheduleOptions
        self.assignments: list[HouseholdScheduleAssignment]
        self.report: HouseholdScheduleReport

    @override
    def setUp(self) -> None:
        self.options = {
            "robot_id": "private-mop",
            "name": "private-night",
            "enabled": True,
            "frequency": "WEEKLY",
            "start": {"day": [5, 6], "hour": 22, "min": 30},
            "end": {"day": [6, 0], "hour": 7, "min": 0},
            "commands": [
                {"command": {"command": "start_dnd"}},
                {"command": {"command": "pause"}},
                {"command": {"command": "dock"}},
            ],
            "end_commands": [{"command": {"command": "stop_dnd"}}],
        }
        self.assignments = [
            {"schedule_id": "private-assignment", "options": self.options}
        ]
        self.report = {
            "household_schedules": [
                {
                    "household_schedule_id": "private-group",
                    "schedules": self.assignments,
                }
            ]
        }

    async def test_overnight_household_windows_and_disabled_robot(self):
        self.assignments.append(
            {
                "schedule_id": "private-other",
                "options": {
                    **self.options,
                    "robot_id": "vacuum",
                    "enabled": False,
                },
            }
        )
        self.report["household_schedules"].append(
            {
                "household_schedule_id": "routine",
                "schedules": [
                    {
                        "schedule_id": "clean",
                        "options": {
                            "robot_id": "vacuum",
                            "commands": [{"favorite_id": "routine"}],
                            "enabled": True,
                            "frequency": "ONCE",
                            "start": self.options["start"],
                        },
                    }
                ],
            }
        )
        (home,) = parse_households(
            [
                {
                    "household_id": "home/one",
                    "household_name": "home",
                    "household_robots": [
                        {"robot_id": "private-mop"},
                        {"robot_id": "vacuum"},
                    ],
                }
            ]
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.url.raw_path,
                b"/v1/households/home%2Fone/settings/schedule",
            )
            return httpx2.Response(200, json=self.report)

        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="demo")
            mop, vacuum = await client.do_not_disturb_schedules(home)
            (clean,) = await client.smart_clean_schedules(home)
        self.assertEqual(clean.favorite_id, "routine")
        self.assertEqual(mop.household_id, "home/one")
        self.assertEqual(
            mop.household_schedule_id, vacuum.household_schedule_id
        )
        self.assertEqual(
            (mop.robot_id, vacuum.robot_id), ("private-mop", "vacuum")
        )
        self.assertEqual(mop.schedule_id, "private-assignment")
        self.assertEqual(mop.days, {Day.FRIDAY, Day.SATURDAY})
        self.assertTrue(mop.repeats_weekly)
        self.assertIn("private", repr(mop))
        for day, hour, minute, active in (
            (3, 6, 59, False),
            (3, 22, 29, False),
            (3, 22, 30, True),
            (4, 0, 0, True),
            (4, 7, 0, False),
            (4, 23, 59, True),
            (5, 6, 59, True),
            (5, 7, 0, False),
            (5, 23, 0, False),
        ):
            local = datetime(2025, 1, day, hour, minute)
            with self.subTest(local=local):
                self.assertIs(mop.active_at(local), active)
                self.assertFalse(vacuum.active_at(local))

    def test_quiet_period_requires_name_and_distinct_local_minutes(self):
        entry = ScheduledDoNotDisturb(
            name="Night",
            days=frozenset({Day.FRIDAY}),
            local_time=time(21),
            end_time=time(6),
            enabled=True,
            repeats_weekly=True,
        )
        for change in (
            {"name": ""},
            {"end_time": time(21)},
            {"end_time": time(6, 0, 1)},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(entry, **change)
        self.options["name"] = ""
        with self.assertRaises(ValueError):
            parse_do_not_disturb_schedules(self.report, household_id="home")

    async def test_mixed_or_stale_household_cannot_be_overwritten_or_deleted(
        self,
    ):
        (home,) = parse_households(
            [
                {
                    "household_id": "home",
                    "household_name": "Home",
                    "household_robots": [
                        {"robot_id": "private-mop"},
                        {"robot_id": "vac"},
                    ],
                }
            ]
        )
        entry = ScheduledDoNotDisturb(
            name="Weekend",
            days=frozenset({Day.SATURDAY}),
            local_time=time(21),
            end_time=time(6),
            enabled=True,
            repeats_weekly=True,
        )
        (partial,) = parse_do_not_disturb_schedules(
            self.report, household_id="home"
        )
        self.assignments.append(
            {
                "schedule_id": "another",
                "options": {
                    **self.options,
                    "robot_id": "vac",
                    "commands": [{"favorite_id": "routine"}],
                },
            }
        )
        (mixed,) = parse_do_not_disturb_schedules(
            self.report, household_id="home"
        )

        def unexpected(_request: httpx2.Request) -> httpx2.Response:
            self.fail("Unexpected household write")

        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(unexpected),
        ) as http:
            client = Gateway(http, app_id="demo")
            for household, schedule in (
                (home, partial),
                (home, mixed),
                (replace(home, robot_ids=("private-mop",)), mixed),
                (
                    replace(
                        home, household_id="other", robot_ids=("private-mop",)
                    ),
                    partial,
                ),
            ):
                with self.assertRaises(ValueError):
                    await client.replace_do_not_disturb_schedule(
                        household, schedule, entry
                    )
                with self.assertRaises(ValueError):
                    await client.delete_do_not_disturb_schedule(
                        household, schedule
                    )

    def test_quiet_period_follows_its_own_robot_clock(self):
        (item,) = parse_do_not_disturb_schedules(
            self.report, household_id="home"
        )
        at = datetime(2025, 1, 5, 6, tzinfo=UTC)
        reported = cast(
            "ReportedFields",
            cast(
                "object", {"timezone": "Unknown/Example", "localtimeoffset": 0}
            ),
        )
        snapshot: ShadowSnapshot = {
            "timestamp": int(at.timestamp()),
            "state": {"reported": reported},
        }
        missing = parse_current_state(snapshot, robot_id=item.robot_id)
        self.assertIsNone(item.active_for(missing))
        self.assertFalse(replace(item, enabled=False).active_for(missing))
        change = datetime(2025, 1, 5, 6, 30, tzinfo=UTC)
        reported["tz"] = {
            "events": [
                {"dt": 1, "off": 0},
                {"dt": int(change.timestamp()), "off": 60},
            ]
        }
        state = parse_current_state(snapshot, robot_id=item.robot_id)
        self.assertTrue(item.active_for(state))
        self.assertFalse(item.active_for(state, at=change))
        with self.assertRaises(ValueError):
            item.active_for(parse_current_state(snapshot, robot_id="another"))

    def test_same_day_once(self):
        self.options.update(
            frequency="ONCE",
            start={"day": [0], "hour": 0, "min": 0},
            end={"day": [0], "hour": 1, "min": 15},
        )
        (item,) = parse_do_not_disturb_schedules(
            self.report, household_id="home"
        )
        self.assertFalse(item.repeats_weekly)
        self.assertTrue(item.active_at(datetime(2025, 1, 5, 0, 0)))
        self.assertFalse(item.active_at(datetime(2025, 1, 5, 1, 15)))
        self.assertFalse(item.active_at(datetime(2025, 1, 6, 0, 0)))

    def test_incompatible_end_and_unrecognized_actions(self):
        ends: tuple[ScheduleStart, ...] = (
            {"day": [5, 6], "hour": 7, "min": 0},
            {"day": [0, 6], "hour": 7, "min": 0},
            self.options["start"],
        )
        for end in ends:
            self.options["end"] = end
            with self.subTest(end=end), self.assertRaises(ValueError):
                parse_do_not_disturb_schedules(
                    self.report, household_id="home"
                )
        self.options["end_commands"] = []
        with self.assertRaisesRegex(ValueError, "stop command"):
            parse_do_not_disturb_schedules(self.report, household_id="home")
        self.options["commands"].reverse()
        self.assertEqual(
            parse_do_not_disturb_schedules(self.report, household_id="home"),
            [],
        )


class SmartCleanWrites(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.home: Household
        self.entry: ScheduledSmartClean
        self.requests: list[httpx2.Request]
        self.response: httpx2.Response
        self.client: Gateway

    @override
    async def asyncSetUp(self) -> None:
        (self.home,) = parse_households(
            [
                {
                    "household_id": "home",
                    "household_name": "House",
                    "household_robots": [{"robot_id": "unit"}],
                }
            ]
        )
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "routine",
                    "smart_clean": {"robot_id": "unit", "pmap_id": "floor"},
                    "commanddefs": [
                        {
                            "robot_id": "unit",
                            "command": "start",
                            "smart_clean_id": "recommendation",
                        }
                    ],
                }
            ]
        )
        self.entry = ScheduledSmartClean(
            favorite=favorite,
            days=frozenset({Day.TUESDAY}),
            local_time=time(0, 0),
            enabled=False,
            repeats_weekly=False,
        )
        self.requests = []
        self.response = httpx2.Response(
            200,
            json={
                "household_schedule_id": "group",
                "schedules": [
                    {"schedule_id": "row", "options": {"robot_id": "unit"}}
                ],
            },
        )

        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            return self.response

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://account.example",
                transport=httpx2.MockTransport(handle),
            )
        )
        self.client = Gateway(http, app_id="test")

    async def test_unnamed_once_omits_timebox_and_schedule_ids(self):
        await self.client.create_smart_clean_schedule(self.home, self.entry)
        (request,) = self.requests
        self.assertEqual(
            json.loads(request.content),
            {
                "schedules": [
                    {
                        "options": {
                            "enabled": False,
                            "frequency": "ONCE",
                            "start": {"day": [2], "hour": 0, "min": 0},
                            "robot_id": "unit",
                            "commands": [{"favorite_id": "routine"}],
                        }
                    }
                ]
            },
        )

    async def test_missing_confirmation_and_http_error_are_not_retried(self):
        self.response = httpx2.Response(
            200, json={"household_schedule_id": "group", "schedules": []}
        )
        with self.assertRaisesRegex(ValueError, "confirm"):
            await self.client.create_smart_clean_schedule(
                self.home, self.entry
            )
        self.assertEqual(len(self.requests), 1)
        self.response = httpx2.Response(503)
        with self.assertRaises(CloudResponseError):
            await self.client.create_smart_clean_schedule(
                self.home, self.entry
            )
        self.assertEqual(len(self.requests), 2)

    async def test_invalid_timebox_or_unrelated_favorite_prevents_post(self):
        self.assertRaises(ValueError, replace, self.entry, timebox_minutes=20)
        for ids in ((), ("other",), ("unit", "unit")):
            with self.assertRaises(ValueError):
                await self.client.create_smart_clean_schedule(
                    replace(self.home, robot_ids=ids), self.entry
                )
        regular = replace(self.entry.favorite, smart_clean=False)
        with self.assertRaises(ValueError):
            await self.client.create_smart_clean_schedule(
                self.home, replace(self.entry, favorite=regular)
            )
        self.assertEqual(self.requests, [])

    def group(
        self, members: Iterable[tuple[str, HouseholdScheduleAction]]
    ) -> list[SmartCleanSchedule]:
        return parse_smart_clean_schedules(
            {
                "household_schedules": [
                    {
                        "household_schedule_id": "group",
                        "schedules": [
                            {
                                "schedule_id": "assignment-" + robot,
                                "options": {
                                    "robot_id": robot,
                                    "enabled": True,
                                    "frequency": "WEEKLY",
                                    "start": {
                                        "day": [4],
                                        "hour": 12,
                                        "min": 0,
                                    },
                                    "commands": [action],
                                },
                            }
                            for robot, action in members
                        ],
                    }
                ]
            },
            household_id="home",
        )

    async def test_both_writes_reject_incomplete_mixed_or_unrelated_groups(
        self,
    ):
        action: HouseholdScheduleAction = {"favorite_id": "routine"}
        (single,) = self.group([("unit", action)])
        pair = replace(self.home, robot_ids=("unit", "other"))
        (mixed,) = self.group(
            [
                ("unit", action),
                (
                    "other",
                    cast(
                        "HouseholdScheduleAction",
                        cast("object", {"command": "start"}),
                    ),
                ),
            ]
        )
        split, _ = self.group(
            [("unit", action), ("other", {"favorite_id": "another"})]
        )
        for household, schedule in (
            (pair, single),
            (pair, mixed),
            (pair, split),
            (self.home, replace(single, household_id="other")),
            (self.home, replace(single, schedule_id="wrong")),
            (self.home, replace(single, household_schedule_id="..")),
        ):
            with self.subTest(household=household, schedule=schedule):
                with self.assertRaises(ValueError):
                    await self.client.replace_smart_clean_schedule(
                        household, schedule, self.entry
                    )
                with self.assertRaises(ValueError):
                    await self.client.delete_smart_clean_schedule(
                        household, schedule
                    )
        self.assertEqual(self.requests, [])

    def test_duplicate_robot_ids_cannot_overwrite_an_assignment(self):
        action: HouseholdScheduleAction = {"favorite_id": "routine"}
        with self.assertRaisesRegex(ValueError, "Duplicate robot"):
            self.group([("unit", action), ("unit", action)])

    async def test_failed_edits_never_retry_or_create_a_new_schedule(self):
        (single,) = self.group([("unit", {"favorite_id": "routine"})])
        self.response = httpx2.Response(503)
        with self.assertRaises(CloudResponseError):
            await self.client.replace_smart_clean_schedule(
                self.home, single, self.entry
            )
        with self.assertRaises(CloudResponseError):
            await self.client.delete_smart_clean_schedule(self.home, single)
        self.assertEqual([r.method for r in self.requests], ["PUT", "DELETE"])
        self.assertEqual(self.requests[1].content, b"")
