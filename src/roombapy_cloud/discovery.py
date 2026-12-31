"""Service routing for Classic apps and robots."""

import locale
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NotRequired, TypedDict, cast

import httpx

from ._http import public_get, robot_path_segment
from .account import AccountRobot
from .exceptions import RoombaCloudServiceError
from .sku import is_china_sku


@dataclass(frozen=True, slots=True)
class MqttRoute:
    host: str
    iot_topic_prefix: str
    robot_topic_prefix: str


@dataclass(frozen=True, slots=True)
class Deployment:
    """App endpoints for one deployment. A service may be unavailable."""

    aws_region: str | None
    authenticated_gateway: str | None
    public_gateway: str | None
    mqtt_host: str | None
    mqtt_url: str | None
    iot_topic_prefix: str | None
    robot_topic_prefix: str | None
    user_services_base: str | None
    secure_certificate_base: str | None = None

    def mqtt_route(self) -> MqttRoute:
        """Require the three connection fields checked by Classic."""
        if not self.mqtt_url:
            raise RoombaCloudServiceError("Missing MQTT endpoint")
        if not self.iot_topic_prefix:
            raise RoombaCloudServiceError("Missing shadow topic prefix")
        if not self.robot_topic_prefix:
            raise RoombaCloudServiceError("Missing robot topic prefix")
        return MqttRoute(
            self.mqtt_url, self.iot_topic_prefix, self.robot_topic_prefix
        )


@dataclass(frozen=True, slots=True)
class IdentityService:
    api_key: str = field(repr=False)
    datacenter_domain: str


@dataclass(frozen=True, slots=True)
class AppServices:
    """Classic app service discovery, with cache lifetime in seconds."""

    current_deployment: str
    deployments: Mapping[str, Deployment]
    ttl_seconds: int | None
    identity: IdentityService | None = None

    def deployment_for(self, robot: AccountRobot) -> Deployment | None:
        """Use the current deployment only when the robot has no deployment ID."""
        return self.deployments.get(
            robot.deployment_id or self.current_deployment
        )

    def for_robot(self, robot: AccountRobot) -> Deployment:
        deployment = self.deployment_for(robot)
        if deployment is None:
            raise RoombaCloudServiceError(
                "Robot deployment missing from service discovery"
            )
        return deployment


class _Deployment(TypedDict, total=False):
    awsRegion: str
    httpBaseAuth: str
    httpBase: str
    mqttHost: str
    mqtt: str
    iotTopics: str
    irbtTopics: str
    userServicesBase: str
    httpProdSecBaseAuth: str
    discoveryTTL: int


class _AssetDiscovery(_Deployment, total=False):
    svcDeplId: str
    potentialRobotIdsTimestampMap: dict[str, int]


@dataclass(frozen=True, slots=True)
class AssetServices:
    """Service endpoints for an unassociated robot and any replacement ID candidates."""

    robot_id: str = field(repr=False)
    deployment_id: str | None = field(repr=False)
    deployment: Deployment
    ttl_seconds: int | None
    potential_robot_ids: frozenset[str] = field(repr=False)


class _Gigya(TypedDict):
    api_key: str
    datacenter_domain: str


class _AppDiscovery(TypedDict):
    gigya: NotRequired[_Gigya]
    current_deployment: str
    deployments: dict[str, _Deployment]
    discoveryTTL: NotRequired[int]


def parse_app_services(response: _AppDiscovery) -> AppServices:
    """Read the Classic app's deployment map and effective discovery TTL."""
    current = response["current_deployment"]
    records = response["deployments"]
    if current not in records:
        raise ValueError("Current deployment missing from service discovery")
    ttl = response.get("discoveryTTL")
    if ttl is None or ttl == -1:
        ttl = records[current].get("discoveryTTL")
    deployments = {key: _deployment(row) for key, row in records.items()}
    identity = response.get("gigya")
    return AppServices(
        current,
        MappingProxyType(deployments),
        _ttl_seconds(ttl),
        IdentityService(identity["api_key"], identity["datacenter_domain"])
        if identity
        else None,
    )


def _ttl_seconds(ttl: int | None) -> int | None:
    if ttl is not None and type(ttl) is not int:
        raise TypeError("Expected an integer discoveryTTL")
    if ttl == 0:
        ttl = 1800
    elif ttl == -1:
        ttl = None
    return ttl


def _deployment(row: _Deployment) -> Deployment:
    return Deployment(
        aws_region=row.get("awsRegion"),
        authenticated_gateway=row.get("httpBaseAuth"),
        public_gateway=row.get("httpBase"),
        mqtt_host=row.get("mqttHost"),
        mqtt_url=row.get("mqtt"),
        iot_topic_prefix=row.get("iotTopics"),
        robot_topic_prefix=row.get("irbtTopics"),
        user_services_base=row.get("userServicesBase"),
        secure_certificate_base=row.get("httpProdSecBaseAuth"),
    )


def system_country() -> str:
    """Use the locale territory, with Classic's US default when absent."""
    try:
        language, _ = locale.getlocale()
    except ValueError:
        return "US"
    if language:
        parts = language.partition("@")[0].replace("-", "_").split("_")
        for part in parts[1:]:
            if len(part) == 2 and part.isascii() and part.isalpha():
                return part.upper()
    return "US"


def normalize_country(country_code: str) -> str:
    if (
        len(country_code) != 2
        or not country_code.isascii()
        or not country_code.isalpha()
    ):
        raise ValueError("Expected a two-letter country code")
    return country_code.upper()


async def _discover(
    country: str, china_domain: bool, path: str, http: httpx.AsyncClient | None
) -> httpx.Response:
    environment = "prod-cn" if country == "CN" else "prod"
    domain = "irobot.cn" if china_domain else "irobotapi.com"
    url = f"https://disc-{environment}.iot.{domain}/v1/{path}"
    if http is None:
        async with httpx.AsyncClient() as client:
            return await public_get(client, url)
    return await public_get(http, url)


async def discover_app_services(
    country_code: str, *, http: httpx.AsyncClient | None = None
) -> AppServices:
    """Discover production endpoints for a two-letter country code.

    An optional caller-owned HTTP client must be suitable for public requests.
    """
    country = normalize_country(country_code)
    response = await _discover(
        country,
        country == "CN",
        f"discover/endpoints?country_code={country}",
        http,
    )
    return parse_app_services(cast("_AppDiscovery", response.json()))


async def discover_asset_services(
    country_code: str,
    *,
    robot_id: str,
    sku: str,
    http: httpx.AsyncClient | None = None,
) -> AssetServices:
    """Look up an unassociated Classic robot by its ID and SKU.

    The app country selects the production environment. The SKU selects the
    domain. For account robots use AppServices.for_robot instead.
    """
    country = normalize_country(country_code)
    response = await _discover(
        country,
        is_china_sku(sku),
        f"robot/discover/{robot_path_segment(robot_id)}",
        http,
    )
    data = cast("_AssetDiscovery", response.json())
    candidates = data.get("potentialRobotIdsTimestampMap", {})
    return AssetServices(
        robot_id=robot_id,
        deployment_id=data.get("svcDeplId"),
        deployment=_deployment(data),
        ttl_seconds=_ttl_seconds(data.get("discoveryTTL")),
        potential_robot_ids=frozenset(candidates),
    )


@dataclass(frozen=True, slots=True)
class RobotServices:
    """Robot-side service discovery values, including the advertised TTL in seconds."""

    mqtt_host: str
    http_base: str
    iot_topic_prefix: str
    robot_topic_prefix: str
    deployment_id: str
    ttl_seconds: int


class _RobotDiscovery(TypedDict):
    mqtt: str
    httpBase: str
    iotTopics: str
    irbtTopics: str
    svcDeplId: str
    discoveryTTL: int


def parse_robot_services(response: _RobotDiscovery) -> RobotServices:
    """Read a decoded /v1/robot/discover response without applying a refresh policy."""
    if type(response["discoveryTTL"]) is not int:
        raise TypeError("Expected an integer discoveryTTL")
    return RobotServices(
        mqtt_host=response["mqtt"],
        http_base=response["httpBase"],
        iot_topic_prefix=response["iotTopics"],
        robot_topic_prefix=response["irbtTopics"],
        deployment_id=response["svcDeplId"],
        ttl_seconds=response["discoveryTTL"],
    )
