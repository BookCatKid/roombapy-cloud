"""Android 7.18.0 ServiceDiscoveryImpl with constructed deployment records."""

import unittest
from unittest.mock import patch

import httpx2

from roombapy_cloud import (
    CloudResponseError,
    RoombaCloudClient,
    RoombaCloudServiceError,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.discovery import (
    discover_app_services,
    discover_asset_services,
    parse_app_services,
)
from tests.fixtures import MISSION


class AppDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_client_uses_locale_country_unless_overridden(self):
        for language, override, country in (
            ("fr_CA", None, "CA"),
            ("zh-Hans-CN", None, "CN"),
            ("de_DE", "fr", "FR"),
            ("en", None, "US"),
            (None, None, "US"),
        ):

            def respond(
                request: httpx2.Request, expected: str = country
            ) -> httpx2.Response:
                self.assertEqual(request.url.params["country_code"], expected)
                return httpx2.Response(503)

            with patch("locale.getlocale", return_value=(language, "UTF-8")):
                async with httpx2.AsyncClient(
                    transport=httpx2.MockTransport(respond)
                ) as http:
                    client = RoombaCloudClient(
                        "test@example.org",
                        "dummy",
                        http=http,
                        country_code=override,
                    )
                    with self.assertRaises(CloudResponseError):
                        await client.connect()

    async def test_country_selects_production_discovery_host(self):
        for country, host in (
            ("gb", "disc-prod.iot.irobotapi.com"),
            ("CN", "disc-prod-cn.iot.irobot.cn"),
        ):
            with self.subTest(country=country):

                def respond(
                    request: httpx2.Request,
                    country: str = country,
                    host: str = host,
                ) -> httpx2.Response:
                    self.assertEqual(request.method, "GET")
                    self.assertEqual(
                        str(request.url),
                        f"https://{host}/v1/discover/endpoints?country_code={country.upper()}",
                    )
                    self.assertNotIn("authorization", request.headers)
                    self.assertNotIn("cookie", request.headers)
                    return httpx2.Response(
                        200,
                        json={
                            "current_deployment": "main",
                            "deployments": {
                                "main": {
                                    "awsRegion": "region",
                                    "mqttHost": "broker.example",
                                    "iotTopics": "cloud",
                                }
                            },
                        },
                    )

                async with httpx2.AsyncClient(
                    transport=httpx2.MockTransport(respond),
                    headers={"Authorization": "test-only"},
                    cookies={"session": "test-only"},
                ) as http:
                    services = await discover_app_services(country, http=http)
                    self.assertFalse(http.is_closed)
                deployment = services.deployments[services.current_deployment]
                self.assertEqual(deployment.aws_region, "region")
                self.assertEqual(deployment.mqtt_host, "broker.example")
                self.assertEqual(deployment.iot_topic_prefix, "cloud")
                self.assertIsNone(services.ttl_seconds)

    def test_deployment_preserves_secure_certificate_base(self) -> None:
        services = parse_app_services(
            {
                "current_deployment": "main",
                "deployments": {
                    "main": {
                        "httpBaseAuth": "https://gateway.example/",
                        "httpProdSecBaseAuth": (
                            "https://certificate.example/"
                        ),
                    }
                },
            }
        )
        deployment = services.deployments["main"]
        self.assertEqual(
            deployment.secure_certificate_base,
            "https://certificate.example/",
        )

    async def test_robots_use_their_own_authenticated_gateways(self):
        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return httpx2.Response(
                    200,
                    json={
                        "current_deployment": "west",
                        "deployments": {
                            "west": {
                                "httpBaseAuth": "https://west.example/stage/",
                                "httpBase": "https://public.example/",
                            },
                            "east": {
                                "httpBaseAuth": "https://east.example/stage"
                            },
                        },
                    },
                )
            expected = {
                "/stage/v1/mop/missionhistory": "east.example",
                "/stage/v1/vacuum/missionhistory": "west.example",
            }
            self.assertEqual(request.url.host, expected[request.url.path])
            return httpx2.Response(
                200, json=[{**MISSION, "nMssn": 1, "startTime": 1}]
            )

        mop, vacuum = read_inventory(
            {
                "robots": {
                    "mop": {
                        "sku": "m610820",
                        "password": "dummy",
                        "svcDeplId": "east",
                    },
                    "vacuum": {"sku": "R980020", "password": "dummy"},
                }
            }
        ).robots
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            services = await discover_app_services("US", http=http)
            client = Gateway(http, app_id="app", services=services)
            for robot in (mop, vacuum):
                (mission,) = await client.mission_history(robot)
                self.assertEqual(mission.robot_id, robot.robot_id)

    async def test_household_history_keeps_routed_robots(self) -> None:
        services = parse_app_services(
            {
                "current_deployment": "main",
                "deployments": {
                    "main": {"httpBaseAuth": "https://default.example"},
                    "public": {"httpBase": "https://public.example"},
                },
            }
        )
        robots = read_inventory(
            {
                "robots": {
                    key: {
                        "sku": "i710020",
                        "password": "dummy",
                        "svcDeplId": key,
                    }
                    for key in ("absent", "main", "public")
                }
            }
        ).robots

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(
                str(request.url.copy_with(query=None)),
                "https://default.example/v1/main/missionhistory",
            )
            return httpx2.Response(200, json=[MISSION])

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond)
        ) as http:
            client = Gateway(http, app_id="app", services=services)
            history = await client.household_history(robots)

        (entry,) = history.missions
        self.assertIs(entry.robot, robots[1])
        self.assertEqual(entry.mission.number, 1901)
        missing, public = history.failures
        self.assertIs(missing.robot, robots[0])
        self.assertIs(public.robot, robots[2])
        self.assertIsInstance(missing.error, RoombaCloudServiceError)
        self.assertIsInstance(public.error, RoombaCloudServiceError)
        self.assertIn("deployment missing", str(missing.error))
        self.assertIn("No authenticated gateway", str(public.error))

    async def test_insecure_deployment_never_falls_back_to_another_host(
        self,
    ) -> None:
        def unexpected(_request: httpx2.Request) -> httpx2.Response:
            self.fail("Unexpected HTTP request")

        services = parse_app_services(
            {
                "current_deployment": "main",
                "deployments": {
                    "main": {"httpBaseAuth": "https://default.example"},
                    "insecure": {"httpBaseAuth": "http://insecure.example"},
                },
            }
        )
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(unexpected)
        ) as http:
            client = Gateway(http, app_id="app", services=services)
            for key in ("insecure",):
                (robot,) = read_inventory(
                    {
                        "robots": {
                            "r": {
                                "sku": "i710020",
                                "password": "dummy",
                                "svcDeplId": key,
                            }
                        }
                    }
                ).robots
                with self.subTest(key=key), self.assertRaises(ValueError):
                    await client.mission_history(robot)

    def test_app_cache_lifetime(self):
        # updateServiceDiscoveryDataCache selects the outer TTL first.
        for outer, inner, expected in [
            (60, 300, 60),
            (0, 300, 1800),
            (-1, 300, 300),
            (-1, 0, 1800),
        ]:
            with self.subTest(outer=outer, inner=inner):
                services = parse_app_services(
                    {
                        "current_deployment": "a",
                        "discoveryTTL": outer,
                        "deployments": {"a": {"discoveryTTL": inner}},
                    }
                )
                self.assertEqual(services.ttl_seconds, expected)

    def test_missing_current_deployment_is_not_an_empty_result(self):
        with self.assertRaisesRegex(ValueError, "Current deployment"):
            parse_app_services({"current_deployment": "a", "deployments": {}})


class AssetDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_sku_domain_is_independent_of_app_environment(self):
        # Android getAssetServiceDiscoveryUrl and SkuUtils.isSkuOfType(China).
        for country, sku, expected in (
            ("US", "i710020", "disc-prod.iot.irobotapi.com"),
            ("CN", "i710080", "disc-prod-cn.iot.irobot.cn"),
            ("US", "M610080", "disc-prod.iot.irobot.cn"),
            ("CN", "M610820", "disc-prod-cn.iot.irobotapi.com"),
        ):
            with self.subTest(country=country, sku=sku):

                def respond(
                    request: httpx2.Request, host: str = expected
                ) -> httpx2.Response:
                    self.assertEqual(request.method, "GET")
                    self.assertEqual(
                        str(request.url),
                        f"https://{host}/v1/robot/discover/device",
                    )
                    self.assertNotIn("authorization", request.headers)
                    return httpx2.Response(
                        200,
                        json={
                            "httpBaseAuth": "https://gateway.example/stage",
                            "awsRegion": "region",
                            "svcDeplId": "deployment",
                            "discoveryTTL": 0,
                            "potentialRobotIdsTimestampMap": {
                                "first": 100,
                                "second": 200,
                            },
                        },
                    )

                async with httpx2.AsyncClient(
                    transport=httpx2.MockTransport(respond),
                    headers={"Authorization": "dummy"},
                ) as http:
                    result = await discover_asset_services(
                        country, robot_id="device", sku=sku, http=http
                    )
                    self.assertFalse(http.is_closed)
                self.assertEqual(result.robot_id, "device")
                self.assertEqual(result.deployment_id, "deployment")
                self.assertEqual(
                    result.deployment.authenticated_gateway,
                    "https://gateway.example/stage",
                )
                self.assertEqual(result.deployment.aws_region, "region")
                self.assertEqual(result.ttl_seconds, 1800)
                self.assertEqual(
                    result.potential_robot_ids, {"first", "second"}
                )
                self.assertIn("first", repr(result))

    async def test_discovery_failure_does_not_include_robot_id(self):
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda request: httpx2.Response(404, text="private-robot")
            )
        ) as http:
            with self.assertRaises(CloudResponseError) as caught:
                await discover_asset_services(
                    "GB", robot_id="private-robot", sku="i710020", http=http
                )
        self.assertEqual(caught.exception.status_code, 404)
        self.assertNotIn("private-robot", str(caught.exception))
