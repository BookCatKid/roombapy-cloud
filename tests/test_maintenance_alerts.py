"""Synthetic Classic critical counters and localized part catalogs."""

import json
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

import httpx2

from roombapy_cloud import CloudResponseError, RoombaCloudClient
from roombapy_cloud.maintenance import (
    MaintenanceCatalog,
    MaintenanceCatalogPart,
    PartHealth,
    PartLocation,
    PartsResponse,
)

if TYPE_CHECKING:
    from roombapy_cloud.account import AccountRobot


class MaintenanceAlerts(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.responses: dict[str, object]
        self.catalog_response: MaintenanceCatalog
        self.counter_response: PartsResponse
        self.catalog: str
        self.counters: str
        self.paths: list[str]
        self.catalog_status: int
        self.client: RoombaCloudClient
        self.robot: AccountRobot

    @override
    async def asyncSetUp(self) -> None:
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        self.responses = cast(
            "dict[str, object]", json.loads(path.read_text())
        )
        self.catalog = "/v2/en/GB/i710020/parts"
        self.counters = "/v1/robots/downstairs/parts"
        self.paths = []
        self.catalog_status = 200
        self.counter_response = {
            "robot_id": "downstairs",
            "parts": [
                {"part_id": "5", "counter": 74, "count_type": "minutes"},
                {
                    "part_id": "05",
                    "counter": 75,
                    "count_type": "evacs",
                    "count_remaining": 0,
                    "reset_by": "cloud",
                },
                {"part_id": "brush", "counter": -1, "count_type": "minutes"},
                {"part_id": "5", "counter": 76, "count_type": "minutes"},
                {
                    "part_id": "missing",
                    "counter": 100,
                    "count_type": "missions",
                },
            ],
        }
        self.responses[self.counters] = self.counter_response
        guide: MaintenanceCatalogPart = {
            "image": "part.png",
            "guide_url": "https://support.example/part",
        }
        self.catalog_response = {
            "parts": [
                {**guide, "part_id": "5", "part_name": "Filter"},
                {
                    **guide,
                    "part_id": "05",
                    "part_name": "Bag",
                    "part_category": "dock",
                },
            ]
        }

        self.responses[self.catalog] = self.catalog_response

        def respond(request: httpx2.Request) -> httpx2.Response:
            key = request.url.path
            if key in (self.catalog, self.counters):
                self.paths.append(key)
                self.assertEqual(request.method, "GET")
                if key == self.catalog:
                    self.assertNotIn("authorization", request.headers)
                    if self.catalog_status != 200:
                        return httpx2.Response(self.catalog_status)
                else:
                    self.assertIn("authorization", request.headers)
            return httpx2.Response(200, json=self.responses[key])

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        self.client = await self.enterAsyncContext(
            RoombaCloudClient(
                "demo@example.org", "dummy", country_code="GB", http=http
            )
        )
        self.robot, _ = await self.client.robots()

    async def test_critical_counters_keep_order_and_unlisted_parts(
        self,
    ) -> None:
        bag, filter_alert, missing = await self.client.maintenance_alerts(
            self.robot
        )
        self.assertEqual(self.paths, [self.counters, self.catalog])
        self.assertEqual(bag.name, "Bag")
        self.assertIs(bag.location, PartLocation.DOCK)
        self.assertIs(bag.life.health, PartHealth.GOOD)
        self.assertIs(bag.life.user_resettable, False)
        self.assertEqual(bag.life.remaining, 0)
        self.assertEqual(filter_alert.name, "Filter")
        self.assertIs(filter_alert.location, PartLocation.ROBOT)
        self.assertIs(filter_alert.life.health, PartHealth.ALERT)
        self.assertEqual(filter_alert.life.counter, 76)
        self.assertIsNone(filter_alert.life.remaining)
        self.assertEqual(missing.life.part_id, "missing")
        self.assertIsNone(missing.name)
        self.assertIsNone(missing.location)
        self.assertEqual(missing.parts, ())

    async def test_multiple_catalog_matches_keep_one_alert_per_counter(
        self,
    ) -> None:
        catalog = self.catalog_response["parts"]
        catalog.append({**catalog[1], "part_name": "Dock bag"})
        counts = self.counter_response["parts"]
        counts.append({**counts[1], "counter": 89})
        first, _, _, last = await self.client.maintenance_alerts(self.robot)
        self.assertEqual([p.name for p in first.parts], ["Bag", "Dock bag"])
        self.assertEqual(last.parts[0].life, last.life)
        self.assertIsNone(first.name)
        self.assertIs(first.location, PartLocation.DOCK)
        self.assertEqual([first.life.counter, last.life.counter], [75, 89])

    async def test_unavailable_catalog_does_not_hide_critical_counters(
        self,
    ) -> None:
        self.catalog_status = 404
        alerts = await self.client.maintenance_alerts(self.robot)
        self.assertEqual([a.life.counter for a in alerts], [75, 76, 100])
        self.assertTrue(all(a.location is None for a in alerts))
        self.catalog_status = 503
        with self.assertRaises(CloudResponseError):
            await self.client.maintenance_alerts(self.robot)

    async def test_skip_catalog_when_unneeded(self) -> None:
        alerts = await self.client.maintenance_alerts(
            self.robot, resolve_names=False
        )
        self.assertEqual([a.life.counter for a in alerts], [75, 76, 100])
        self.counter_response["parts"] = [
            {"part_id": "5", "counter": 74, "count_type": "minutes"}
        ]
        self.assertEqual(await self.client.maintenance_alerts(self.robot), [])
        self.assertEqual(self.paths, [self.counters, self.counters])
