"""Gateway requests from Android 7.18.0 GetRoombaMissionHistoryAwsSerializer."""

import asyncio
import unittest
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime

import httpx2

from roombapy_cloud import (
    CloudResponseError,
    MissionOutcome,
    join_mission_details,
)
from roombapy_cloud._cloud import Gateway, history_limit
from roombapy_cloud.account import read_inventory
from roombapy_cloud.docks import parse_dock_history
from roombapy_cloud.faults import FaultReason
from roombapy_cloud.maintenance import (
    PartCategory,
    PartHealth,
    PartLocation,
    parse_part_life,
)
from roombapy_cloud.missions import (
    HistoryRecord,
    TravelDestination,
    parse_mission_history,
)
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.registration import (
    RegistrationRecord,
    parse_robot_registration,
)
from tests.assertions import present
from tests.fixtures import MISSION

MOP, VACUUM = read_inventory(
    {
        "robots": {
            "mop": {"sku": "m610820", "password": "dummy", "cap": {}},
            "vacuum": {
                "sku": "i710020",
                "password": "dummy",
                "cap": {"ns": 1},
            },
        }
    }
).robots


class HistoryRetrieval(unittest.IsolatedAsyncioTestCase):
    async def gateway(
        self,
        handler: Callable[[httpx2.Request], httpx2.Response]
        | Callable[[httpx2.Request], Coroutine[None, None, httpx2.Response]],
    ) -> Gateway:
        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://gateway.example/deployment/",
                transport=httpx2.MockTransport(handler),
            )
        )
        return Gateway(http, app_id="test-app")

    async def test_registration_keeps_current_serial_separate_from_history(
        self,
    ):
        # Constructed replacement history and an epoch registration.
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.url.raw_path, b"/deployment/v1/robots?robot_id=mop"
            )
            return httpx2.Response(
                200,
                json={
                    "RobotID": "mop",
                    "SerialNumber": "current-private",
                    "sku": "m610820",
                    "built_as_sku": "m610820",
                    "family": "Braava",
                    "series": "m6",
                    "family_variant": "m6",
                    "min_utc_reg_date": 0,
                    "is_refurbished": True,
                    "is_raas": False,
                    "serial_history": [
                        {
                            "serial_number": "previous-private",
                            "effective_from": 86400,
                        },
                        {
                            "serial_number": "original-private",
                            "effective_from": 0,
                        },
                    ],
                },
            )

        client = await self.gateway(respond)
        record = await client.robot_registration(MOP)
        self.assertEqual(record.sku_type, MOP.sku_type)
        self.assertEqual(
            record.first_registered_at, datetime(1970, 1, 1, tzinfo=UTC)
        )
        self.assertEqual(record.serial_number, "current-private")
        self.assertEqual(record.built_as_sku, "m610820")
        self.assertEqual(record.family, "Braava")
        self.assertEqual(record.series, "m6")
        self.assertEqual(record.family_variant, "m6")
        previous, original = record.serial_history
        self.assertEqual(previous.serial_number, "previous-private")
        self.assertEqual(
            previous.effective_from, datetime(1970, 1, 2, tzinfo=UTC)
        )
        self.assertEqual(original.effective_from, record.first_registered_at)
        self.assertTrue(record.is_refurbished)
        self.assertIs(record.is_raas, False)
        self.assertIsNone(record.is_smartcare)
        self.assertIn("private", repr(record))
        self.assertIn("mop", repr(record))

    async def test_registration_rejects_another_robot_without_exposing_identifiers(
        self,
    ):
        body: RegistrationRecord = {
            "RobotID": "vacuum",
            "SerialNumber": "private",
            "sku": "i710020",
            "serial_history": [],
        }
        client = await self.gateway(
            lambda request: httpx2.Response(200, json=body)
        )
        with self.assertRaises(ValueError) as caught:
            await client.robot_registration(MOP)
        for identifier in ("mop", "vacuum", "private"):
            self.assertNotIn(identifier, str(caught.exception))

    def test_registration_with_only_required_fields(self):
        record = parse_robot_registration(
            {
                "RobotID": "vacuum",
                "SerialNumber": "private",
                "sku": "i710020",
                "serial_history": [],
            },
            robot_id="vacuum",
        )
        self.assertIsNone(record.first_registered_at)
        self.assertIsNone(record.is_raas)
        self.assertIsNone(record.is_smartcare)
        self.assertIs(record.is_refurbished, False)
        self.assertEqual(record.serial_history, ())

    async def test_account_to_history_with_default_query(self):
        def history(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.url.raw_path,
                b"/deployment/v1/vacuum/missionhistory?app_id=test-app&maxReports=100"
                + b"&filterType=omit_quickly_canceled_not_scheduled"
                + b"&supportedDoneCodes=dndEnd,returnHomeEnd",
            )
            return httpx2.Response(
                200,
                json=[
                    {
                        **MISSION,
                        "nMssn": 2,
                        "startTime": 120,
                        "done": "dndEnd",
                        "runM": 0,
                    },
                    {
                        **MISSION,
                        "nMssn": 1,
                        "startTime": 60,
                        "done": "returnHomeEnd",
                    },
                ],
            )

        client = await self.gateway(history)
        first, second = await client.mission_history(VACUUM)
        self.assertEqual((first.number, second.number), (2, 1))
        self.assertEqual(first.robot_id, "vacuum")
        self.assertEqual(first.cleaning_minutes, 0)
        self.assertIs(first.outcome, MissionOutcome.DND_END)
        self.assertIs(second.outcome, MissionOutcome.RETURN_HOME_END)

    async def test_history_fault_numbers_follow_the_requested_robot(self):
        (wichita,) = read_inventory(
            {"robots": {"yard": {"sku": "T72-test", "password": "dummy"}}}
        ).robots
        payload: list[HistoryRecord] = [
            {**MISSION, "nMssn": 1, "startTime": 3, "pauseId": 85},
            {**MISSION, "nMssn": 2, "startTime": 2, "pauseId": 252},
            {**MISSION, "nMssn": 3, "startTime": 1, "pauseId": 255},
        ]
        client = await self.gateway(
            lambda request: httpx2.Response(200, json=payload)
        )
        bridge, weather, dock = await client.mission_history(wichita)
        self.assertIs(present(bridge.fault).reason, FaultReason.PATH_BLOCKED)
        forecast = present(weather.fault)
        self.assertIs(forecast.reason, FaultReason.RAIN_FORECAST)
        self.assertEqual(forecast.number, 252)
        self.assertEqual(present(dock.fault).number, 255)
        empty = parse_dock_history({"EvacReports": []})
        detail = join_mission_details(dock, dock_history=empty)
        self.assertEqual(detail.evacuation_reports, ())
        self.assertEqual(present(detail.fault).number, 255)
        self.assertIs(detail.fault, dock.fault)
        unknown, weather, dock = await client.mission_history(VACUUM)
        self.assertIsNone(unknown.fault)
        self.assertEqual(present(weather.fault).number, 52)
        self.assertEqual(present(dock.fault).number, 55)

    async def test_past_year_selects_age_and_filter_can_be_disabled(self):
        def history(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                request.url.raw_path,
                b"/deployment/v1/mop/missionhistory?app_id=test-app&maxAge=365"
                + b"&supportedDoneCodes=dndEnd,returnHomeEnd",
            )
            return httpx2.Response(200, json=[])

        client = await self.gateway(history)
        self.assertEqual(
            await client.mission_history(
                MOP, limit="past_year", omit_quickly_cancelled=False
            ),
            [],
        )

    async def test_http_failure_keeps_private_context_out_of_error(self):
        client = await self.gateway(
            lambda request: httpx2.Response(403, text="private detail")
        )
        with self.assertRaises(CloudResponseError) as caught:
            await client.mission_history(MOP)
        self.assertEqual(caught.exception.status_code, 403)
        for private in ("test-app", "mop", "private detail"):
            self.assertNotIn(private, str(caught.exception))

    async def test_cancelled_read_leaves_client_available(self):
        started = asyncio.Event()

        async def history(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/vacuum/missionhistory"):
                started.set()
                await asyncio.Future()
            return httpx2.Response(
                200, json=[{**MISSION, "nMssn": 1, "startTime": 60}]
            )

        client = await self.gateway(history)
        task = asyncio.create_task(client.mission_history(VACUUM))
        await started.wait()
        self.assertTrue(task.cancel())
        with self.assertRaises(asyncio.CancelledError):
            await task
        (run,) = await client.mission_history(MOP)
        self.assertEqual(run.robot_id, "mop")

    async def test_visit_names_require_matching_robot_map_version_and_area_type(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/pmaps"):
                return httpx2.Response(
                    200,
                    json=[
                        {
                            "pmap_id": "floor",
                            "active_pmapv_id": "v2",
                            "active_pmapv_details": {
                                "regions": [{"id": "3", "name": "Kitchen"}],
                                "zones": [{"id": "3", "name": "Table"}],
                            },
                        }
                    ],
                )
            version = {"pmapId": "floor", "pmapvId": "v2"}
            area = {**version, "status": 0, "passCount": 1}
            events = [
                {
                    "type": "travel",
                    "ts": 85,
                    "ets": 90,
                    "travel": {
                        **version,
                        "pmapvId": "v1",
                        "dest": "room",
                        "rid": "3",
                    },
                },
                {
                    "type": "travel",
                    "ts": 35,
                    "ets": 40,
                    "travel": {
                        **version,
                        "dest": "zone",
                        "zid": "3",
                        "status": 1,
                    },
                },
                {
                    "type": "travel",
                    "ts": 0,
                    "ets": 10,
                    "travel": {
                        **version,
                        "dest": "room",
                        "regionId": 3,
                        "status": 0,
                    },
                },
                {
                    "type": "room",
                    "ts": 90,
                    "ets": 105,
                    "room": {**area, "rid": "3", "pmapvId": "v1"},
                },
                {
                    "type": "zone",
                    "ts": 40,
                    "ets": 85,
                    "zone": {**area, "zid": "3"},
                },
                {
                    "type": "room",
                    "ts": 10,
                    "ets": 35,
                    "room": {**area, "regionId": 3},
                },
            ]
            return httpx2.Response(
                200,
                json=[
                    {
                        **MISSION,
                        "nMssn": 1,
                        "startTime": 0,
                        "timeline": {"finEvents": events},
                    }
                ],
            )

        client = await self.gateway(respond)
        maps = await client.smart_maps(VACUUM)
        (run,) = await client.mission_history(VACUUM, smart_maps=maps)
        self.assertEqual(
            [v.name for v in present(run.visits)], ["Kitchen", "Table", None]
        )
        rooms = present(run.room_visits)
        self.assertEqual([r.room_id for r in rooms], ["3", "3"])
        (zone,) = present(run.zone_visits)
        self.assertEqual(zone.zone_id, "3")
        self.assertEqual(zone.name, "Table")
        kitchen, table, old = (
            present(i.travel) for i in present(run.intervals)
        )
        self.assertIs(kitchen.destination, TravelDestination.ROOM)
        self.assertIs(table.destination, TravelDestination.ZONE)
        self.assertEqual(kitchen.version, rooms[0].version)
        self.assertEqual(
            (kitchen.area_id, table.area_id, old.area_id), ("3", "3", "3")
        )
        self.assertEqual(
            (kitchen.name, table.name, old.name), ("Kitchen", "Table", None)
        )
        self.assertIn("Kitchen", repr(kitchen))
        (other,) = await client.mission_history(MOP, smart_maps=maps)
        self.assertTrue(all(v.name is None for v in present(other.visits)))
        self.assertTrue(
            all(
                present(i.travel).name is None
                for i in present(other.intervals)
            )
        )

    async def test_full_window_preserves_duplicates_and_sorts_by_report_time(
        self,
    ):
        # Constructed out-of-order window with repeated numbers and tied timestamps.
        calls: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            calls.append(request.url.params["maxReports"])
            older: HistoryRecord = {
                **MISSION,
                "nMssn": 99,
                "startTime": 90,
                "timestamp": 100,
                "missionId": "older",
            }
            return httpx2.Response(
                200,
                json=[
                    older,
                    {
                        **MISSION,
                        "nMssn": 1,
                        "startTime": 20,
                        "timestamp": 120,
                        "missionId": "newer",
                    },
                    {
                        **MISSION,
                        "nMssn": 99,
                        "startTime": 80,
                        "timestamp": 100,
                        "missionId": "same-time",
                    },
                    older,
                ],
            )

        client = await self.gateway(respond)
        missions = await client.mission_history(VACUUM, limit=4)
        self.assertEqual([m.number for m in missions], [1, 99, 99, 99])
        self.assertEqual(
            [m.mission_id for m in missions],
            ["newer", "older", "same-time", "older"],
        )
        self.assertEqual(calls, ["4"])

    async def test_history_preserves_ties_absent_start_times_repeats_and_links(
        self,
    ):
        # Constructed from the Android history reader's field defaults.
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.params["maxReports"], "3")
            return httpx2.Response(
                200,
                json=[
                    {
                        **MISSION,
                        "nMssn": 10,
                        "startTime": 150,
                        "timestamp": 200,
                        "missionId": "source",
                    },
                    {
                        **MISSION,
                        "nMssn": 10,
                        "startTime": None,
                        "timestamp": 200,
                        "missionId": "source",
                    },
                    {
                        **MISSION,
                        "nMssn": 11,
                        "startTime": -1,
                        "timestamp": 200,
                        "missionId": "follow-up",
                        "linked_mssn_id": "source",
                    },
                ],
            )

        client = await self.gateway(respond)
        first, repeated, follow_up = await client.mission_history(
            VACUUM, limit=3
        )
        self.assertEqual(
            [m.number for m in (first, repeated, follow_up)],
            [10, 10, 11],
        )
        self.assertEqual(first.started_at, datetime.fromtimestamp(150, UTC))
        self.assertIsNone(repeated.started_at)
        self.assertIsNone(follow_up.started_at)
        self.assertEqual(follow_up.linked_mission_id, "source")
        self.assertEqual(
            follow_up.linked_missions((first, repeated, follow_up)),
            (first, repeated),
        )

    async def test_household_history_orders_attributes_limits_and_keeps_duplicates(
        self,
    ):
        robot_a, robot_b = read_inventory(
            {
                "robots": {
                    "vacuum-a": {
                        "sku": "i710020",
                        "name": "Same name",
                        "password": "dummy",
                    },
                    "vacuum-b": {
                        "sku": "i710020",
                        "name": "Same name",
                        "password": "dummy",
                    },
                }
            }
        ).robots
        requests: list[tuple[str, str | None, str | None]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(
                (
                    request.url.path,
                    request.url.params.get("maxReports"),
                    request.url.params.get("filterType"),
                )
            )
            if request.url.path.endswith("/vacuum-a/missionhistory"):
                return httpx2.Response(
                    200,
                    json=[
                        {
                            **MISSION,
                            "nMssn": 5,
                            "missionId": "a-new",
                            "timestamp": 300,
                        },
                        {
                            **MISSION,
                            "nMssn": 5,
                            "missionId": "a-new",
                            "timestamp": 300,
                        },
                        {
                            **MISSION,
                            "nMssn": 4,
                            "missionId": "a-old",
                            "timestamp": 100,
                        },
                    ],
                )
            if request.url.path.endswith("/vacuum-b/missionhistory"):
                return httpx2.Response(
                    200,
                    json=[
                        {
                            **MISSION,
                            "nMssn": 5,
                            "missionId": "b-new",
                            "timestamp": 300,
                        },
                        {
                            **MISSION,
                            "nMssn": 3,
                            "missionId": "b-old",
                            "timestamp": 250,
                        },
                    ],
                )
            return httpx2.Response(404)

        client = await self.gateway(respond)
        history = await client.household_history(
            (robot_a, robot_b),
            limit=2,
            omit_quickly_cancelled=False,
        )
        self.assertFalse(history.partial)
        self.assertEqual(history.failures, ())
        self.assertEqual(
            requests,
            [
                (
                    "/deployment/v1/vacuum-a/missionhistory",
                    "2",
                    None,
                ),
                (
                    "/deployment/v1/vacuum-b/missionhistory",
                    "2",
                    None,
                ),
            ],
        )
        self.assertEqual(
            [entry.mission.mission_id for entry in history.missions],
            ["a-new", "a-new", "b-new", "b-old", "a-old"],
        )
        self.assertEqual(
            [entry.mission.number for entry in history.missions],
            [5, 5, 5, 3, 4],
        )
        self.assertEqual(
            [entry.robot.robot_id for entry in history.missions],
            ["vacuum-a", "vacuum-a", "vacuum-b", "vacuum-b", "vacuum-a"],
        )
        self.assertEqual(
            [entry.robot.name for entry in history.missions],
            ["Same name"] * 5,
        )
        self.assertIs(history.missions[0].robot, robot_a)
        self.assertIs(history.missions[2].robot, robot_b)

    async def test_household_history_does_not_apply_a_scoped_dock_window_to_another_robot(
        self,
    ):
        robot_a, robot_b = read_inventory(
            {
                "robots": {
                    "vacuum-a": {"sku": "i710020", "password": "dummy"},
                    "vacuum-b": {"sku": "i710020", "password": "dummy"},
                }
            }
        ).robots
        dock_reads: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/evachistory"):
                robot_id = request.url.params["robotId"]
                dock_reads.append(robot_id)
                return httpx2.Response(
                    200,
                    json={
                        "EvacReports": [
                            {
                                "dockId": "base",
                                "dockVer": "one",
                                "dockSku": "4816446",
                                "robotId": robot_id,
                                "evacType": "example",
                                "nMssn": 4,
                                "state": 0,
                                "timestamp": 20,
                                "full": False,
                                "fullTransition": False,
                            }
                        ]
                    },
                )
            return httpx2.Response(200, json=[{**MISSION, "nMssn": 4}])

        client = await self.gateway(respond)
        dock = await client.dock_history(robot_a)
        partial = await client.household_history(
            (robot_a, robot_b), dock_history=dock
        )
        first, second = partial.missions
        self.assertTrue(first.mission.evacuation_reported)
        self.assertIsNone(second.mission.evacuation_reported)
        complete = await client.household_history(
            (robot_a, robot_b), dock_history=dock, include_reports=True
        )
        self.assertEqual(dock_reads, ["vacuum-a", "vacuum-b"])
        self.assertEqual(
            [
                present(entry.mission.evacuation_reports)[0].robot_id
                for entry in complete.missions
            ],
            ["vacuum-a", "vacuum-b"],
        )

    async def test_household_history_reports_failed_robot_as_partial(
        self,
    ):
        robot_a, robot_b = read_inventory(
            {
                "robots": {
                    "vacuum-a": {"sku": "i710020", "password": "dummy"},
                    "vacuum-b": {"sku": "i710020", "password": "dummy"},
                }
            }
        ).robots

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/vacuum-a/missionhistory"):
                return httpx2.Response(503)
            return httpx2.Response(
                200,
                json=[
                    {
                        **MISSION,
                        "nMssn": 2,
                        "missionId": "b-run",
                        "timestamp": 20,
                    }
                ],
            )

        client = await self.gateway(respond)
        history = await client.household_history((robot_a, robot_b), limit=1)
        self.assertTrue(history.partial)
        (failure,) = history.failures
        self.assertIs(failure.robot, robot_a)
        assert isinstance(failure.error, CloudResponseError)
        self.assertEqual(failure.error.status_code, 503)
        self.assertEqual(
            [
                (entry.robot.robot_id, entry.mission.mission_id)
                for entry in history.missions
            ],
            [("vacuum-b", "b-run")],
        )

    async def test_map_without_details_preserves_visits(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/pmaps"):
                return httpx2.Response(
                    200, json=[{"pmap_id": "map", "active_pmapv_id": "rev"}]
                )
            area = {
                "pmapId": "map",
                "pmapvId": "rev",
                "rid": "2",
                "status": 0,
                "passCount": 1,
            }
            event = {
                "type": "room",
                "ts": 10,
                "ets": 30,
                "room": area,
            }
            return httpx2.Response(
                200,
                json=[
                    {
                        **MISSION,
                        "nMssn": 1,
                        "timestamp": 40,
                        "timeline": {"finEvents": [event]},
                    }
                ],
            )

        client = await self.gateway(respond)
        maps = await client.smart_maps(VACUUM)
        (run,) = await client.mission_history(VACUUM, smart_maps=maps)
        self.assertIsNone(run.started_at)
        (visit,) = present(run.room_visits)
        self.assertIsNone(visit.name)
        self.assertEqual(visit.elapsed.total_seconds(), 20)

    async def test_configured_history_uses_the_service_window(self):
        def history(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                request.url.raw_path,
                b"/deployment/v1/vacuum/missionhistory?filterType=omit_quickly_canceled_not_scheduled"
                + b"&supportedDoneCodes=dndEnd,returnHomeEnd&app_id=test-app",
            )
            return httpx2.Response(
                200, json=[{**MISSION, "nMssn": 7, "timestamp": 300}]
            )

        client = await self.gateway(history)
        (mission,) = await client.mission_history(VACUUM, limit="app_default")
        self.assertEqual(mission.number, 7)
        with self.assertRaisesRegex(ValueError, "quick cancellations"):
            await client.mission_history(
                VACUUM, limit="app_default", omit_quickly_cancelled=False
            )

    async def test_history_at_the_gateway_report_limit(self) -> None:
        def history(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.params["maxReports"], "100")
            self.assertNotIn("maxAge", request.url.params)
            self.assertNotIn("filterType", request.url.params)
            return httpx2.Response(200, json=[MISSION])

        client = await self.gateway(history)
        (mission,) = await client.mission_history(
            VACUUM, limit=100, omit_quickly_cancelled=False
        )
        self.assertEqual(mission.number, 1901)
        self.assertIs(mission.outcome, MissionOutcome.CANCELLED)
        self.assertEqual(mission.cleaning_minutes, 0)
        for invalid in (True, -1, 0, 65536):
            with self.assertRaises(ValueError):
                await client.mission_history(VACUUM, limit=invalid)
        for value in (None, "all"):
            self.assertRaises(ValueError, history_limit, value)

    async def test_help_catalog_scopes_numbers_and_keeps_first_link(
        self,
    ) -> None:
        # US m610820 catalog, including both entries for refusal 38.
        base = "https://prod-help-content.care.irobotapi.com/web/en-US/"

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.path, "/v2/help/en/US/m610820")
            self.assertNotIn("authorization", request.headers)
            return httpx2.Response(
                200,
                json={
                    "otherContent": [
                        {"id": "Error 1", "content": base + "17763.html"},
                        {
                            "id": "Charging Error 1",
                            "content": base + "21106.html",
                        },
                        {
                            "id": "Start-Refuse 16",
                            "content": base + "2444.html",
                        },
                        {
                            "id": "Start-Refuse 38",
                            "content": base + "19601.html",
                        },
                        {
                            "id": "Start-Refuse 38",
                            "content": base + "21123.html",
                        },
                        {
                            "id": "installing_pad",
                            "content": base + "17803.html",
                        },
                    ]
                },
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            catalog = await Gateway(
                http, app_id="demo", country_code="US", language_tag="en"
            ).help_catalog(MOP)
        stuck, charging, refused = parse_mission_history(
            [
                {**MISSION, "pauseId": 1},
                {**MISSION, "pauseId": 101},
                {**MISSION, "pauseId": 216},
            ]
        )
        self.assertEqual(
            catalog.for_fault(present(stuck.fault)), base + "17763.html"
        )
        self.assertEqual(
            catalog.for_fault(present(charging.fault)), base + "21106.html"
        )
        self.assertEqual(
            catalog.for_fault(present(refused.fault)), base + "2444.html"
        )
        self.assertEqual(
            catalog.for_readiness(ReadinessReason.CHARGE_TIMEOUT),
            base + "19601.html",
        )
        self.assertEqual(catalog.pad_installation, base + "17803.html")

    async def test_catalog_keeps_product_and_part_links_separate(self) -> None:
        # The US Combo j9+ catalog lists two SKUs for the cleaning pad.
        (combo,) = read_inventory(
            {"robots": {"unit": {"sku": "c975840", "password": "dummy"}}}
        ).robots

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.url.path, "/v2/en/US/c975840/parts")
            self.assertNotIn("authorization", request.headers)
            return httpx2.Response(
                200,
                json={
                    "buyPartsUrl": "https://example.org/catalog",
                    "parts": [
                        {
                            "part_id": "135",
                            "part_name": "care_cleaning_pad_dmc",
                            "sku": "4785885,4785886",
                            "part_category": None,
                            "part_name_id": "pad",
                            "clean_interval_text_id": "wash",
                            "replace_interval_text_id": "replace",
                            "image": "pad.png",
                            "guide_url": "https://example.org/guide",
                            "robot_health_image": "health.png",
                            "robot_health_description_id": "care",
                            "buy_url": "https://example.org/pads",
                        }
                    ],
                },
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            cloud = Gateway(
                http, app_id="demo", country_code="US", language_tag="en"
            )
            catalog = await cloud.maintenance_catalog(combo)
        (pad,) = catalog.parts
        self.assertEqual(catalog.buy_parts_url, "https://example.org/catalog")
        self.assertEqual(pad.buy_url, "https://example.org/pads")
        self.assertEqual(pad.guide_url, "https://example.org/guide")
        self.assertEqual(pad.skus, ("4785885", "4785886"))
        self.assertEqual(pad.part_id, "135")
        self.assertEqual(pad.health_image, "health.png")
        self.assertEqual(pad.health_description_id, "care")
        self.assertEqual(pad.name_id, "pad")
        self.assertEqual(pad.cleaning_interval_id, "wash")
        self.assertEqual(pad.replacement_interval_id, "replace")
        self.assertIs(pad.location, PartLocation.ROBOT)

    async def test_localized_maintenance_parts_join_counters_by_id(self):
        requests: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(str(request.url))
            self.assertEqual(request.method, "GET")
            if request.url.host == "content-prod.iot.irobotapi.com":
                self.assertNotIn("authorization", request.headers)
                return httpx2.Response(
                    200,
                    json={
                        "parts": [
                            {
                                "part_id": "5",
                                "part_name": "Brush",
                                "image": "brush.png",
                                "guide_url": "https://support.example/brush",
                                "clean_interval": "Weekly",
                            },
                            {
                                "part_id": "05",
                                "part_name": "Filter",
                                "part_category": "dock",
                                "image": "filter.png",
                                "guide_url": "https://support.example/filter",
                                "replace_interval": "Every two months",
                            },
                        ]
                    },
                )
            self.assertEqual(request.headers["authorization"], "test-only")
            return httpx2.Response(
                200,
                json={
                    "robot_id": "vacuum",
                    "parts": [
                        {
                            "part_id": "05",
                            "counter": 82,
                            "counter_category": "replacement",
                            "count_type": "minutes",
                            "count_remaining": 0,
                        },
                        {
                            "part_id": "7",
                            "counter": 30,
                            "count_type": "minutes",
                        },
                    ],
                },
            )

        async with httpx2.AsyncClient(
            base_url="https://gateway.example/",
            headers={"Authorization": "test-only"},
            transport=httpx2.MockTransport(respond),
        ) as http:
            cloud = Gateway(
                http,
                app_id="test-app",
                country_code="GB",
                language_tag="en-GB",
            )
            brush, part = await cloud.maintenance_parts(
                VACUUM, include_life=True
            )
        self.assertEqual(
            requests,
            [
                "https://content-prod.iot.irobotapi.com/v2/en-GB/GB/i710020/parts",
                "https://gateway.example/v1/robots/vacuum/parts",
            ],
        )
        self.assertIs(brush.location, PartLocation.ROBOT)
        self.assertIs(part.location, PartLocation.DOCK)
        life = present(part.life)
        self.assertIs(life.category, PartCategory.REPLACEMENT)
        self.assertEqual(brush.cleaning_interval, "Weekly")
        self.assertIsNone(brush.life)
        self.assertIsNone(brush.skus)
        self.assertIsNone(brush.buy_url)
        self.assertEqual(part.name, "Filter")
        self.assertEqual(part.replacement_interval, "Every two months")
        self.assertIsNone(part.cleaning_interval)
        self.assertEqual(life.remaining, 0)
        self.assertIs(life.health, PartHealth.ALERT)

    async def test_catalog_only_lookup_skips_the_robot_gateway(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                str(request.url),
                "https://integrate-prod-cn.iot.irobot.cn/content/v2/zh-CN/CN/m610820/parts",
            )
            return httpx2.Response(
                200,
                json={
                    "parts": [
                        {
                            "part_id": "1",
                            "part_name": "Pad",
                            "image": "pad.png",
                            "guide_url": "https://support.example/pad",
                        },
                    ]
                },
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            cloud = Gateway(
                http,
                app_id="test-app",
                country_code="CN",
                language_tag="zh-CN",
            )
            (pad,) = await cloud.maintenance_parts(MOP)
        self.assertEqual(pad.name, "Pad")
        self.assertIsNone(pad.life)

    async def test_maintenance_catalog_routing_uses_selected_country(self):
        for country, language, expected in (
            (
                "cn",
                "zh-CN",
                "https://integrate-prod-cn.iot.irobot.cn/content/v1/app/parts/zh-CN/CN/m610820",
            ),
            (
                "IL",
                "he-IL",
                "https://content-prod.iot.irobotapi.com/v1/app/parts/iw-IL/IL/m610820",
            ),
        ):
            with self.subTest(country=country):

                def respond(
                    request: httpx2.Request, expected: str = expected
                ) -> httpx2.Response:
                    self.assertEqual(str(request.url), expected)
                    self.assertNotIn("authorization", request.headers)
                    return httpx2.Response(200, json={"maintenance": []})

                async with httpx2.AsyncClient(
                    transport=httpx2.MockTransport(respond),
                    auth=("unused", "unused"),
                ) as http:
                    client = Gateway(
                        http,
                        app_id="test-app",
                        country_code=country,
                        language_tag=language,
                    )
                    self.assertEqual(
                        await client.maintenance_thresholds(MOP), []
                    )

    async def test_maintenance_catalog_does_not_follow_redirects_or_mask_errors(
        self,
    ):
        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                request.url.host, "content-prod.iot.irobotapi.com"
            )
            return httpx2.Response(
                302, headers={"Location": "https://other.example/"}
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond), follow_redirects=True
        ) as http:
            client = Gateway(
                http,
                app_id="test-app",
                country_code="US",
                language_tag="en-US",
            )
            with self.assertRaises(CloudResponseError) as error:
                await client.maintenance_thresholds(VACUUM)
            self.assertEqual(error.exception.status_code, 302)

    async def test_catalog_requires_locale_before_sending_a_request(self):
        client = await self.gateway(
            lambda _: self.fail("Unexpected catalog request")
        )
        with self.assertRaisesRegex(ValueError, "country code"):
            await client.maintenance_thresholds(VACUUM)

    async def test_reset_rejects_cloud_unknown_and_cross_robot_parts(self):
        def unexpected(_request: httpx2.Request) -> httpx2.Response:
            self.fail("Unexpected request for an ineligible part")

        client = await self.gateway(unexpected)
        for source, resettable in (
            ("cloud", False),
            ("future", None),
            ("user", True),
        ):
            (part,) = parse_part_life(
                {
                    "robot_id": "mop",
                    "parts": [
                        {
                            "part_id": "filter",
                            "counter": 92,
                            "count_type": "minutes",
                            "reset_by": source,
                        }
                    ],
                }
            )
            self.assertIs(part.user_resettable, resettable)
            with self.assertRaises(ValueError):
                await client.reset_part(VACUUM if resettable else MOP, part)

    async def test_part_reset_does_not_follow_redirects(self):
        attempts: list[tuple[str, str]] = []

        def redirect(request: httpx2.Request) -> httpx2.Response:
            attempts.append((request.method, request.url.host))
            return httpx2.Response(
                307, headers={"location": "https://elsewhere.example/"}
            )

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(redirect),
            base_url="https://robot.example",
            follow_redirects=True,
        ) as http:
            client = Gateway(http, app_id="test")
            (part,) = parse_part_life(
                {
                    "robot_id": "mop",
                    "parts": [
                        {
                            "part_id": "pad",
                            "counter": 5,
                            "count_type": "missions",
                            "reset_by": "user",
                        }
                    ],
                }
            )
            with self.assertRaises(CloudResponseError) as error:
                await client.reset_part(MOP, part)
            self.assertEqual(error.exception.status_code, 307)
            self.assertEqual(attempts, [("POST", "robot.example")])
