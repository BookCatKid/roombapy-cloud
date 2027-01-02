"""Constructed cases from Android GetDockEvacuationHistoryAwsDeserializer."""

import unittest
from datetime import UTC, datetime

import httpx2

from roombapy_cloud import MissionInitiator, MissionOutcome
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.docks import (
    DockLifetimeRecord,
    DockState,
    EvacuationRecord,
    parse_dock_history,
)
from roombapy_cloud.faults import FaultKind, FaultReason
from roombapy_cloud.missions import HistoryRecord, parse_mission_history
from tests.assertions import present
from tests.fixtures import MISSION


def report() -> EvacuationRecord:
    return {
        "dockId": "base",
        "dockVer": "one",
        "robotId": "vacuum",
        "evacType": "example",
        "state": 0,
        "timestamp": 1577836800,
        "full": False,
        "fullTransition": False,
    }


class EvacuationHistory(unittest.TestCase):
    def test_partial_clog_and_inoperable_vacuum_have_distinct_effects(
        self,
    ) -> None:
        base: EvacuationRecord = {**report(), "dockPn": "part", "nMssn": 1}
        history = parse_dock_history(
            {"EvacReports": [{**base, "state": 355}, {**base, "state": 352}]}
        )
        warning, failure = present(history.reports)
        self.assertIs(warning.dock_state, DockState.PARTIAL_CLOG)
        self.assertIsNone(warning.mission_error)
        self.assertIs(failure.mission_error, DockState.VACUUM_INOPERABLE)

    def test_evacuation_reports_resolve_first_dock_error_without_overriding_robot(
        self,
    ):
        base: EvacuationRecord = {**report(), "dockSku": "4816446", "nMssn": 0}
        dock = parse_dock_history(
            {
                "EvacReports": [
                    {**base, "robotId": "other", "state": 350},
                    {**base, "nMssn": None, "state": 354},
                    {**base, "state": 303},
                    {**base, "state": 355},
                    {**base, "state": 361},
                    {**base, "state": 353},
                    {**base, "state": 351},
                ]
            }
        )
        record: HistoryRecord = {
            **MISSION,
            "nMssn": 0,
            "startTime": 100,
            "done": "ok",
            "evacs": 0,
        }
        jobs = parse_mission_history(
            [{**record, "pauseId": code} for code in (0, 12, 9812)],
            robot_id="vacuum",
            dock_history=dock,
        )
        finished, interrupted, unknown = jobs
        self.assertEqual(
            [r.dock_state for r in present(finished.evacuation_reports)],
            [303, 355, 361, 353, 351],
        )
        self.assertEqual(
            finished.evacuation_reports, dock.reports_for(finished)
        )
        self.assertTrue(finished.evacuation_reported)
        self.assertEqual(finished.evacuations, 0)
        self.assertEqual(finished.error_code, 0)
        self.assertIs(finished.outcome, MissionOutcome.COMPLETED)
        fault = present(finished.fault)
        self.assertIs(fault.kind, FaultKind.DOCK)
        self.assertIs(fault.reason, DockState.BAG_FULL)
        self.assertIs(
            present(interrupted.fault).reason, FaultReason.CLIFF_SENSOR
        )
        self.assertEqual(
            interrupted.evacuation_reports, finished.evacuation_reports
        )
        self.assertEqual(unknown.error_code, 9812)
        self.assertIsNone(unknown.fault)

    def test_report_presence_is_independent_of_errors_and_history_availability(
        self,
    ):
        record: HistoryRecord = {**MISSION, "nMssn": 1, "startTime": 1}
        dock = parse_dock_history(
            {
                "EvacReports": [
                    {**report(), "nMssn": 1, "dockPn": "part", "state": state}
                    for state in (
                        300,
                        301,
                        302,
                        303,
                        304,
                        305,
                        355,
                        361,
                        362,
                        363,
                    )
                ]
            }
        )
        present, absent = parse_mission_history(
            [record, {**record, "nMssn": 2}],
            robot_id="vacuum",
            dock_history=dock,
        )
        self.assertTrue(present.evacuation_reported)
        self.assertIsNone(present.fault)
        self.assertFalse(absent.evacuation_reported)
        self.assertEqual(absent.evacuation_reports, ())
        for history in (None, parse_dock_history({"LifetimeData": []})):
            (unknown,) = parse_mission_history(
                [record], robot_id="vacuum", dock_history=history
            )
            self.assertIsNone(unknown.evacuation_reports)
            self.assertIsNone(unknown.evacuation_reported)
        with self.assertRaisesRegex(ValueError, "robot ID"):
            parse_mission_history([record], dock_history=dock)

    def test_reports_preserve_mission_scope_and_multiple_evacuations(
        self,
    ) -> None:
        first: EvacuationRecord = {
            **report(),
            "dockSku": "4816446",
            "evacType": "rmtApp",
            "nMssn": 0,
        }
        second: EvacuationRecord = {
            **report(),
            "dockPn": "part",
            "nMssn": 0,
            "state": 7,
            "full": True,
            "fullTransition": True,
        }
        history = parse_dock_history(
            {
                "EvacReports": [
                    first,
                    {**first, "robotId": "other"},
                    second,
                    {**first, "nMssn": None},
                    {**first, "nMssn": -1},
                ]
            }
        )
        (mission,) = parse_mission_history(
            [{**MISSION, "nMssn": 0, "startTime": 1577836800}],
            robot_id="vacuum",
        )
        a, b = present(history.reports_for(mission))
        self.assertIs(a.initiator, MissionInitiator.REMOTE_APP)
        self.assertIs(b.initiator, MissionInitiator.UNKNOWN)
        self.assertEqual(b.raw_initiator, "example")
        self.assertEqual(a.reported_at, datetime(2020, 1, 1, tzinfo=UTC))
        self.assertEqual((a.dock_sku, a.dock_part_number), ("4816446", None))
        self.assertFalse(a.full)
        self.assertEqual((b.dock_sku, b.dock_part_number), (None, "part"))
        self.assertTrue(b.full_transition)
        self.assertEqual((a.dock_state, b.dock_state), (0, 7))
        self.assertEqual(len(present(history.reports)), 5)
        reports = present(history.reports)
        self.assertIsNone(reports[3].mission_number)
        self.assertIsNone(reports[4].mission_number)
        self.assertIsNone(history.lifetime_evacuations)

    def test_scoped_dock_history_cannot_establish_another_robots_outcome(self):
        (mission,) = parse_mission_history([MISSION], robot_id="other")
        history = parse_dock_history({"EvacReports": []}, robot_id="vacuum")
        with self.assertRaisesRegex(ValueError, "another robot"):
            history.reports_for(mission)

    def test_lifetime_counts_are_independent_of_report_window(self):
        counters: DockLifetimeRecord = {
            "dockId": "one",
            "dockVer": "first",
            "totalEvacs": 120,
            "totalEvacTime": 500,
            "numDocks": 201,
            "motorCount": 99,
            "evacsSinceBagFull": 0,
        }
        history = parse_dock_history(
            {
                "EvacReports": [],
                "LifetimeData": [
                    counters,
                    {
                        **counters,
                        "dockId": "two",
                        "totalEvacs": 9,
                        "lastSwDate": 1577836800,
                    },
                ],
            }
        )
        first, second = present(history.lifetime)
        self.assertEqual(history.reports, ())
        self.assertEqual(history.lifetime_evacuations, 129)
        self.assertEqual(first.evacuations_since_bag_full, 0)
        self.assertEqual(first.total_dockings, 201)
        self.assertIsNone(first.last_software_update)
        self.assertEqual(
            second.last_software_update, datetime(2020, 1, 1, tzinfo=UTC)
        )
        self.assertEqual(second.dock_id, "two")

    def test_absent_reports_are_unknown(self):
        history = parse_dock_history({"LifetimeData": []})
        self.assertEqual(history.lifetime_evacuations, 0)
        self.assertIsNone(history.reports)

    def test_android_sku_eligibility_is_independent_of_dock_presence(self):
        for sku in (
            "i710020",
            "s915820",
            "i310020",
            "j715020",
            "i115020",
            "Y115020",
            "j915020",
            "m610820",
            "R980020",
            "4816446",
        ):
            with self.subTest(sku=sku):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "robot": {
                                "sku": sku,
                                "password": "dummy",
                                "cap": {},
                            }
                        }
                    }
                ).robots
                self.assertEqual(
                    robot.supports_dock_evacuation_history,
                    sku not in {"m610820", "R980020", "4816446"},
                )


class EvacuationRequests(unittest.IsolatedAsyncioTestCase):
    async def test_mission_history_uses_supplied_dock_window(self):
        paths: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            paths.append(request.url.path)
            if request.url.path == "/v1/evachistory":
                return httpx2.Response(
                    200,
                    json={
                        "EvacReports": [
                            {
                                **report(),
                                "nMssn": 4,
                                "dockSku": "4816446",
                                "state": 360,
                            }
                        ]
                    },
                )
            return httpx2.Response(
                200,
                json=[{**MISSION, "nMssn": 4, "startTime": 1, "done": "cncl"}],
            )

        (robot,) = read_inventory(
            {"robots": {"vacuum": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="app")
            dock = await client.dock_history(robot)
            (job,) = await client.mission_history(robot, dock_history=dock)
        self.assertEqual(
            paths, ["/v1/evachistory", "/v1/vacuum/missionhistory"]
        )
        self.assertIs(job.outcome, MissionOutcome.CANCELLED)
        self.assertIs(
            present(job.fault).reason, DockState.COMMUNICATION_FAILURE
        )
        self.assertEqual(job.error_code, 0)
        self.assertEqual(job.evacuation_reports, dock.reports)

    async def test_report_count_replaces_age(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.url.raw_path,
                b"/stage/v1/evachistory?robotId=vacuum&maxReports=5",
            )
            return httpx2.Response(200, json={"EvacReports": []})

        (robot,) = read_inventory(
            {"robots": {"vacuum": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example/stage",
            transport=httpx2.MockTransport(respond),
        ) as http:
            result = await Gateway(http, app_id="app").dock_history(
                robot, max_reports=5
            )
        self.assertEqual(result.reports, ())
