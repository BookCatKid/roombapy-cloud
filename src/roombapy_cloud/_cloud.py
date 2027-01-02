"""Access to the Classic app's authenticated API gateway."""

import asyncio
from collections.abc import AsyncGenerator, Iterable, Mapping
from dataclasses import replace
from itertools import batched
from typing import Literal, NotRequired, TypedDict, cast
from urllib.parse import quote, urlencode

import awscrt.mqtt_request_response as mqtt
import httpx2
from cryptography.hazmat.primitives.asymmetric import rsa

from ._aws import StreamTransport, require_payload, subscription
from ._broker import Broker
from ._http import gateway_error, gateway_url, public_get, robot_path_segment
from ._topics import validate_prefix, validate_thing_name
from .account import (
    AccountInventory,
    AccountRobot,
    LiveRouteIssue,
    RobotOwnership,
)
from .account import resolve_robot as _resolve_robot
from .area_history import AreaHistory
from .client import ShadowClient, shadow_version
from .commands import (
    Cleaning,
    CommandPayload,
    cleaning_command,
    team_command,
)
from .controls import ControlClient, remote_command
from .discovery import AppServices, MqttRoute, normalize_country
from .docks import DockHistory, DockHistoryRecord, parse_dock_history
from .estimates import TimeEstimate, TimeEstimateReport, parse_time_estimates
from .exceptions import (
    CloudResponseError,
    RoombaCloudConnectionError,
    RoombaCloudError,
    RoombaCloudServiceError,
)
from .favorites import (
    Favorite,
    FavoriteDraft,
    FavoriteRecord,
    favorite_payload,
    favorite_starts,
    parse_favorites,
    saved_favorite_id,
)
from .geometry import (
    MapDocument,
    MapGeometry,
    parse_map_geometry,
)
from .help import HelpCatalog, parse_help_catalog
from .household_history import (
    HouseholdHistory,
    HouseholdHistoryFailure,
    HouseholdMission,
)
from .households import (
    DoNotDisturbSchedule,
    Household,
    HouseholdRecord,
    HouseholdScheduleGroup,
    HouseholdScheduleReport,
    ScheduledDoNotDisturb,
    ScheduledSmartClean,
    SmartCleanSchedule,
    created_schedule_id,
    existing_schedule_ids,
    household_schedule_payload,
    parse_do_not_disturb_schedules,
    parse_households,
    parse_smart_clean_schedules,
)
from .maintenance import (
    MaintenanceAlert,
    MaintenanceCatalog,
    MaintenancePart,
    MaintenanceThreshold,
    MaintenanceThresholdReport,
    PartLife,
    PartsCatalog,
    PartsResponse,
    parse_maintenance_thresholds,
    parse_part_life,
    parse_parts_catalog,
)
from .maps import (
    MapRecord,
    MapVersion,
    Room,
    SmartMap,
    Zone,
    parse_smart_maps,
)
from .maps import resolve_floor as _resolve_floor
from .maps import resolve_room as _resolve_room
from .maps import resolve_zone as _resolve_zone
from .mission_maps import (
    MissionMap,
    MissionMapKind,
    MissionMapRevision,
    MissionMapRoute,
    RenderedMapResponse,
    join_mission_run,
    parse_rendered_mission_map,
)
from .missions import (
    HistoricalNames,
    HistoryRecord,
    Mission,
    join_mission_details,
    name_history_areas,
    name_mission_areas,
    parse_mission_history,
)
from .notifications import (
    Notification,
    NotificationBatch,
    NotificationResponse,
    parse_notifications,
    read_notification_message,
)
from .obstacles import (
    DecodedObstacleImage,
    ObstacleImageBundle,
    ObstacleImageMetadata,
    parse_obstacle_bundle,
    parse_obstacle_image_metadata,
    parse_obstacle_image_url,
)
from .preferences import CleaningPreferences
from .registration import (
    RegistrationRecord,
    RobotRegistration,
    parse_robot_registration,
)
from .schedules import (
    ScheduledCleaning,
    append_team_schedule,
    conflicts_with,
    read_entries,
)
from .scores import CleanScoreReport, CleanScores, parse_clean_scores
from .session import AccountSession
from .shadows import (
    ShadowSnapshot,
    UnnamedShadow,
    parse_schedule,
    parse_unnamed_shadow,
)
from .surveys import Survey, SurveyRecord, SurveyReference, parse_survey
from .team_status import TeamRun, TeamSnapshot
from .teaming import (
    TeamAction,
    TeamConfigurationResponse,
    TeamingConfiguration,
    TeamingMission,
    TeamingReport,
    TeamingType,
    TeamMissionResponse,
    TeamSchedule,
    add_team_actions,
    confirm_team_action,
    existing_team_schedule,
    new_team_id,
    parse_teaming_configurations,
    parse_teaming_reports,
)

_FAVORITES = "v1/user/favorites"


MAX_HISTORY_REPORTS = 100
type HistoryLimit = int | Literal["past_year", "app_default"]


def _supplied_geometry(
    geometries: Mapping[MapVersion, MapGeometry] | None,
    robot: AccountRobot,
    version: MapVersion,
) -> MapGeometry | None:
    if geometries is None:
        return None
    geometry = geometries.get(version)
    if geometry is not None and (
        geometry.robot_id != robot.robot_id or geometry.version != version
    ):
        raise ValueError("Map must match the selected robot and revision")
    return geometry


def history_limit(
    value: object, *, omit_quickly_cancelled: bool = True
) -> HistoryLimit:
    if type(value) is int and 1 <= value <= MAX_HISTORY_REPORTS:
        return value
    if value == "past_year":
        return "past_year"
    if value == "app_default":
        if not omit_quickly_cancelled:
            raise ValueError(
                "The configured history request filters quick cancellations"
            )
        return "app_default"
    raise ValueError(
        f"Use 1 to {MAX_HISTORY_REPORTS} reports, 'past_year' or 'app_default'"
    )


class _OwnershipRecord(TypedDict):
    owned: str


class _TeamingShadow(TypedDict):
    shadow: ShadowSnapshot


class _TeamingWrite(TypedDict):
    secondary_robot_id: str
    teaming_type: str
    primary_robot_id: NotRequired[str]
    enable: NotRequired[bool]
    team_id: NotRequired[str]
    teaming_data: NotRequired[TeamSchedule | TeamAction]


def _favorite_path(favorite: Favorite) -> str:
    return f"{_FAVORITES}/{quote(favorite.favorite_id, safe='')}"


def _parts_path(robot: AccountRobot) -> str:
    return f"v1/robots/{robot_path_segment(robot.robot_id)}/parts"


def _household_schedule_path(household: Household) -> str:
    key = household.household_id
    if not key or key in (".", ".."):
        raise ValueError("Expected a household ID")
    return f"v1/households/{quote(key, safe='')}/settings/schedule"


def _schedule_group_path(
    household: Household, schedule: SmartCleanSchedule | DoNotDisturbSchedule
) -> str:
    key = schedule.household_schedule_id
    if not key or key in (".", ".."):
        raise ValueError("Expected a household schedule ID")
    return f"{_household_schedule_path(household)}/{quote(key, safe='')}"


class Gateway:
    """Use a caller-owned HTTP client with authentication for Classic gateways.

    Supply a session and trusted discovery results for signed requests. Without
    a session, the caller provides HTTP authentication and can configure a
    base URL directly for a single deployment.
    """

    def __init__(
        self,
        http: httpx2.AsyncClient | None,
        *,
        app_id: str,
        app_version: str = "0.0.0",
        services: AppServices | None = None,
        session: AccountSession | None = None,
        country_code: str | None = None,
        language_tag: str | None = None,
        app_private_key: rsa.RSAPrivateKey | None = None,
        app_certificate: str | None = None,
    ) -> None:
        if not app_id:
            raise ValueError("Expected an app ID")
        if session is not None and services is None:
            raise ValueError("Session signing requires app service discovery")
        self._session: AccountSession | None = session
        self._transport: httpx2.AsyncClient | None = http
        self._app_id: str = app_id
        self._app_version: str = app_version
        self._country: str | None = (
            None if country_code is None else normalize_country(country_code)
        )
        self._language_tag: str | None = language_tag
        self._services: AppServices | None = services
        self._app_private_key: rsa.RSAPrivateKey | None = app_private_key
        self._app_certificate: str | None = app_certificate

    @property
    def application_id(self) -> str:
        """The caller-supplied app installation ID used by Classic."""
        return self._app_id

    @property
    def app_certificate(self) -> str | None:
        """Current login certificate, supplied certificate or provisioned one."""
        current = (
            None if self._session is None else self._session.app_certificate
        )
        return current if current is not None else self._app_certificate

    @property
    def _http(self) -> httpx2.AsyncClient:
        if self._transport is None:
            raise RoombaCloudConnectionError("Account session is closed")
        return self._transport

    async def robots(
        self, *, refresh: bool = False
    ) -> tuple[AccountRobot, ...]:
        """List Classic devices. Set refresh to renew the account login once."""
        if self._session is None:
            raise RoombaCloudConnectionError("Account session is closed")
        return await self._session.robots(refresh=refresh)

    async def inventory(
        self, *, refresh: bool = False, include_ownership: bool = False
    ) -> AccountInventory:
        """Report Classic candidates, omissions, routing and live authorization.

        include_ownership checks the current account's robots in groups of
        ten. This never claims ownership or changes access.
        """
        if self._session is None or self._services is None:
            raise RoombaCloudConnectionError("Account session is closed")
        services = self._services
        inventory, live = await self._session.inventory(refresh=refresh)
        robots = inventory.robots
        registered_elsewhere = None
        if include_ownership:
            checked: list[AccountRobot] = []
            for group in batched(robots, 10):
                response = await self._request(
                    "POST",
                    None,
                    "v1/robots/owned",
                    members=group,
                    json={"robots": [robot.robot_id for robot in group]},
                )
                records: dict[str, _OwnershipRecord] = {**response.json()}
                checked.extend(
                    replace(
                        robot,
                        ownership=RobotOwnership.from_report(
                            records[robot.robot_id]["owned"]
                        ),
                    )
                    for robot in group
                )
            robots = tuple(checked)
            registered_elsewhere = tuple(
                robot
                for robot in robots
                if robot.ownership is RobotOwnership.OTHER_USER
            )
        unrouted: list[AccountRobot] = []
        issues: list[LiveRouteIssue] = []
        for robot in robots:
            deployment = None
            try:
                deployment = services.for_robot(robot)
                _ = deployment.mqtt_route()
            except RoombaCloudServiceError as exc:
                issues.append(LiveRouteIssue(robot, str(exc)))
            if deployment is None or not deployment.authenticated_gateway:
                unrouted.append(robot)
        return replace(
            inventory,
            robots=robots,
            unrouted=tuple(unrouted),
            live_route_issues=tuple(issues),
            registered_elsewhere=registered_elsewhere,
            without_live_authorization=tuple(
                robot for robot in robots if robot.robot_id not in live
            ),
        )

    async def resolve_robot(self, name: str) -> AccountRobot:
        """Return the account robot with this exact name.

        Duplicate names raise AmbiguousTargetError with every matching
        AccountRobot in candidates.
        """
        return _resolve_robot(await self.robots(), name)

    async def robot_registration(
        self, robot: AccountRobot
    ) -> RobotRegistration:
        """Read registration, current serial number and serial history."""
        path = f"v1/robots?robot_id={quote(robot.robot_id, safe='')}"
        response = await self._request("GET", robot, path)
        return parse_robot_registration(
            cast("RegistrationRecord", response.json()),
            robot_id=robot.robot_id,
        )

    async def notifications(self, robot: AccountRobot) -> list[Notification]:
        """Read the Classic 50-event notification window without changing read state."""
        path = (
            f"v1/robots/{robot_path_segment(robot.robot_id)}/timeline"
            "?event_type=HKC&details_type_filter=all"
            f"&app_version={quote(self._app_version, safe='')}&limit=50"
        )
        response = await self._request("GET", robot, path)
        return parse_notifications(
            cast("NotificationResponse", response.json()),
            robot_id=robot.robot_id,
        )

    async def _obstacle_robot(self, robot: AccountRobot) -> AccountRobot:
        if self._session is not None:
            robot = await self._session.current_robot(robot)
        if not robot.user_cert:
            raise RoombaCloudServiceError(
                "Robot has no cloud user registration certificate; "
                + "register it in the iRobot app first"
            )
        return robot

    def _obstacle_path(
        self, robot: AccountRobot, action: str, mission_number: int
    ) -> str:
        if type(mission_number) is not int:
            raise TypeError("Expected an integer mission number")
        query = urlencode(
            {
                "association_id": self._app_id,
                "mission_num": mission_number,
            }
        )
        return (
            f"v1/robots/{robot_path_segment(robot.robot_id)}"
            f"/imageupload/{action}?{query}"
        )

    async def obstacle_image_metadata(
        self, robot: AccountRobot, mission_number: int
    ) -> ObstacleImageMetadata:
        """Read one mission's obstacle image metadata without downloading images.

        The robot must already have a cloud user registration certificate
        reported by login. This library never creates or registers one.
        """
        target = await self._obstacle_robot(robot)
        response = await self._request(
            "GET",
            target,
            self._obstacle_path(target, "metadata", mission_number),
        )
        try:
            return parse_obstacle_image_metadata(
                cast("Mapping[str, object]", response.json())
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RoombaCloudServiceError(
                "Invalid obstacle image metadata"
            ) from exc

    async def _obstacle_image_url(
        self, robot: AccountRobot, mission_number: int
    ) -> str:
        response = await self._request(
            "GET",
            robot,
            self._obstacle_path(robot, "imagesurl", mission_number),
        )
        try:
            bundle_url = parse_obstacle_image_url(
                cast("Mapping[str, object]", response.json())
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RoombaCloudServiceError(
                "Invalid obstacle image bundle URL"
            ) from exc
        parsed = httpx2.URL(bundle_url)
        if (
            parsed.scheme != "https"
            or not parsed.host
            or parsed.userinfo
            or parsed.fragment
        ):
            raise RoombaCloudServiceError("Invalid obstacle image bundle URL")
        return bundle_url

    async def obstacle_image_url(
        self, robot: AccountRobot, mission_number: int
    ) -> str:
        """Read the signed HTTPS URL for one mission's obstacle image bundle."""
        target = await self._obstacle_robot(robot)
        return await self._obstacle_image_url(target, mission_number)

    async def obstacle_images(
        self,
        robot: AccountRobot,
        mission_number: int,
        *,
        image_ids: Iterable[str] | None = None,
    ) -> tuple[DecodedObstacleImage, ...]:
        """Download and decrypt obstacle images for one mission.

        Requires an application RSA private key and an application
        certificate already reported, supplied or provisioned on connect.
        Pass image_ids to decrypt only selected manifest images.
        """
        if self._app_private_key is None:
            raise RoombaCloudServiceError(
                "An app RSA private key is required to decrypt obstacle images"
            )
        if self.app_certificate is None:
            raise RoombaCloudServiceError(
                "Missing application certificate; provision the app key first"
            )
        bundle = await self.obstacle_image_bundle(robot, mission_number)
        return bundle.decrypt_images(
            app_id=self._app_id,
            private_key=self._app_private_key,
            image_ids=image_ids,
        )

    async def obstacle_image_bundle(
        self, robot: AccountRobot, mission_number: int
    ) -> ObstacleImageBundle:
        """Download and unpack one mission's obstacle image bundle.

        This downloads private mission imagery only when called explicitly.
        Use ObstacleImageBundle.decrypt_images with the caller's app RSA key
        to decrypt selected images; nothing is stored by the library.
        """
        target = await self._obstacle_robot(robot)
        url = await self._obstacle_image_url(target, mission_number)
        response = await public_get(self._http, url)
        try:
            return parse_obstacle_bundle(response.content)
        except (KeyError, TypeError, ValueError) as exc:
            raise RoombaCloudServiceError(
                "Invalid obstacle image bundle"
            ) from exc

    async def survey(
        self, robot: AccountRobot, reference: SurveyReference
    ) -> Survey:
        """Fetch the questions for one notification without submitting a response."""
        if reference.robot_id != robot.robot_id:
            raise ValueError("Survey belongs to another robot")
        if (
            not reference.event_id
            or not reference.survey_id
            or reference.survey_id in (".", "..")
        ):
            raise ValueError("Invalid notification survey reference")
        path = (
            f"v1/insights/surveys/{quote(reference.survey_id, safe='')}"
            f"?event_id={quote(reference.event_id, safe='')}"
        )
        response = await self._request("GET", robot, path)
        return parse_survey(
            cast("SurveyRecord", response.json()), reference=reference
        )

    def _robot_session(
        self, robot: AccountRobot
    ) -> tuple[AccountSession, MqttRoute]:
        if self._services is None or self._session is None:
            raise RoombaCloudConnectionError("Account session is closed")
        return self._session, self._services.for_robot(robot).mqtt_route()

    async def _broker(
        self, robot: AccountRobot
    ) -> tuple[Broker, MqttRoute, AccountRobot]:
        session, route = self._robot_session(robot)
        broker, target = await session.broker(robot, route)
        return broker, route, target

    async def _shadows(
        self, robot: AccountRobot
    ) -> tuple[ShadowClient, AccountRobot]:
        broker, route, target = await self._broker(robot)
        return broker.shadows(route), target

    def watch_notifications(
        self, robot: AccountRobot, *, reports: StreamTransport | None = None
    ) -> AsyncGenerator[NotificationBatch]:
        """Watch a robot's notifications on the account connection.

        Each subscription starts with the gateway window, followed by live batches.
        A snapshot and an overlapping update can contain the same event ID.
        Use contextlib.aclosing when leaving the stream early.
        """
        session = self._session
        if session is None or self._services is None:
            raise RoombaCloudConnectionError("Account session is closed")
        deployment = self._services.deployments[
            self._services.current_deployment
        ]
        if reports is not None:
            prefix = deployment.robot_topic_prefix
            if not prefix:
                raise RoombaCloudServiceError("Missing robot topic prefix")
            return self._notification_batches(session, robot, prefix, reports)
        route = deployment.mqtt_route()
        return session.watch(
            robot,
            route,
            lambda broker, target, ended: self._notification_batches(
                session,
                target,
                route.robot_topic_prefix,
                broker.reports,
                ended,
            ),
            account=True,
        )

    async def _notification_batches(
        self,
        session: AccountSession,
        robot: AccountRobot,
        prefix: str,
        reports: StreamTransport,
        lost: asyncio.Future[None] | None = None,
    ) -> AsyncGenerator[NotificationBatch]:
        validate_prefix(prefix)
        # Keep login results private to the session; this internal caller
        # needs only the account identifier for its notification subscription.
        account_id = (
            await session._login_for((robot,))  # pyright: ignore[reportPrivateUsage]
        ).cognito_id
        validate_thing_name(account_id)
        topic = f"{prefix}/users/{account_id}/event"
        status = mqtt.SubscriptionStatusEventType
        connected = False
        with session.watch_scope() as scope:
            events = scope.enter_context(subscription(reports, topic, lost))
            while True:
                event = await session.session_step(events.get)
                if event is None:
                    return
                if isinstance(event, mqtt.SubscriptionStatusEvent):
                    if event.type == status.SUBSCRIPTION_HALTED:
                        raise RoombaCloudConnectionError(
                            "Notification subscription halted"
                        ) from event.error
                    if event.type == status.SUBSCRIPTION_LOST:
                        connected = False
                        continue
                    window = await session.session_step(
                        lambda: self.notifications(robot)
                    )
                    if window is None:
                        return
                    connected = True
                    yield NotificationBatch(
                        is_snapshot=True, items=tuple(window)
                    )
                elif connected:
                    if event.topic != topic:
                        raise ValueError("Unexpected notification topic")
                    items = read_notification_message(
                        require_payload(event.payload), robot.robot_id
                    )
                    if items:
                        yield NotificationBatch(
                            is_snapshot=False, items=tuple(items)
                        )

    async def _area_maps(
        self,
        robot: AccountRobot,
        resolve_names: bool | Literal["historical"],
        smart_maps: Iterable[SmartMap] | None,
    ) -> Iterable[SmartMap]:
        if smart_maps is not None:
            return smart_maps
        if resolve_names and robot.capabilities.supports_persistent_maps:
            return await self.smart_maps(robot)
        return ()

    async def _mission_reports(
        self,
        robot: AccountRobot,
        dock_history: DockHistory | None,
        teaming_reports: Iterable[TeamingReport] | None,
        *,
        mission: Mission | None = None,
    ) -> tuple[DockHistory | None, Iterable[TeamingReport] | None]:
        if (
            dock_history is None
            and (mission is None or mission.evacuation_reports is None)
            and robot.supports_dock_evacuation_history
        ):
            dock_history = await self.dock_history(robot)
        if (
            teaming_reports is None
            and (mission is None or mission.teaming_reports is None)
            and robot.capabilities.supports_teaming
        ):
            teaming_reports = await self._read_teaming_reports(robot)
        return dock_history, teaming_reports

    async def mission_history(
        self,
        robot: AccountRobot,
        *,
        resolve_names: bool | Literal["historical"] = False,
        include_reports: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        geometries: Mapping[MapVersion, MapGeometry] | None = None,
        dock_history: DockHistory | None = None,
        teaming_reports: Iterable[TeamingReport] | None = None,
        limit: HistoryLimit = MAX_HISTORY_REPORTS,
        omit_quickly_cancelled: bool = True,
    ) -> list[Mission]:
        """Read one history window, newest report first.

        Set limit to 1 through 100 reports (default 100), "past_year"
        for 365 days or "app_default" for the service window with the app's
        fixed quick-cancellation filter.
        Set resolve_names to fetch names and area policies from active
        maps, or supply smart_maps. Pass geometries from mission_maps()
        to fill missing names on exact revisions. Only "historical" downloads
        missing geometry on robots with confirmed persistent map support.
        Historical names do not supply area policies.
        Locations retain their IDs without names if a revision returns 404.
        Set include_reports to attach the supported dock (90 days) and
        teaming reports. Their windows are independent of limit.
        Supplied dock_history and teaming_reports replace the corresponding
        requests. Unrequested or unavailable collections remain unknown.
        Other HTTP failures raise CloudResponseError.
        """
        path = f"v1/{robot_path_segment(robot.robot_id)}/missionhistory"
        app = f"app_id={quote(self._app_id, safe='')}"
        filters = "supportedDoneCodes=dndEnd,returnHomeEnd"
        if omit_quickly_cancelled:
            filters = (
                f"filterType=omit_quickly_canceled_not_scheduled&{filters}"
            )
        limit = history_limit(
            limit, omit_quickly_cancelled=omit_quickly_cancelled
        )
        if limit == "app_default":
            query = f"{filters}&{app}"
        else:
            window = (
                "maxAge=365" if limit == "past_year" else f"maxReports={limit}"
            )
            query = f"{app}&{window}&{filters}"
        response = await self._request("GET", robot, f"{path}?{query}")
        records = cast("list[HistoryRecord]", response.json())
        if (
            records
            and self._session is not None
            and (resolve_names or include_reports)
        ):
            robot = await self._session.current_robot(robot)
        if include_reports and records:
            dock_history, teaming_reports = await self._mission_reports(
                robot, dock_history, teaming_reports
            )
        missions = parse_mission_history(
            records,
            robot_id=robot.robot_id,
            sku=robot.sku,
            dock_history=dock_history,
            teaming_reports=teaming_reports,
            smart_maps=() if smart_maps is None else smart_maps,
        )

        if smart_maps is None and resolve_names:
            maps = await self._area_maps(
                robot, any(m.has_unnamed_areas for m in missions), None
            )
            if maps:
                missions = name_history_areas(
                    missions, maps, robot_id=robot.robot_id
                )
        return await self._historical_names(
            robot, missions, geometries, fetch=resolve_names == "historical"
        )

    async def mission_detail(
        self,
        robot: AccountRobot,
        mission: Mission,
        *,
        resolve_names: bool | Literal["historical"] = False,
        include_reports: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        geometries: Mapping[MapVersion, MapGeometry] | None = None,
        dock_history: DockHistory | None = None,
        teaming_reports: Iterable[TeamingReport] | None = None,
    ) -> Mission:
        """Join names and reports onto an existing mission without reloading history.

        Supply smart_maps for names and policies and geometries from
        mission_maps() for missing names on archived revisions. Set
        resolve_names to fetch active maps, or "historical" to also
        download missing revisions on robots with persistent map support.
        With include_reports, only missing dock and teaming windows are read.
        Supply new windows to replace reports already attached to the mission.
        Faults are reclassified using robot.sku and attached dock reports.
        """
        if not robot.robot_id or mission.robot_id != robot.robot_id:
            raise ValueError("Mission must belong to the selected robot")
        needs_names = resolve_names and mission.has_unnamed_areas
        if self._session is not None and (
            (
                needs_names
                and (smart_maps is None or resolve_names == "historical")
            )
            or (
                include_reports
                and (dock_history is None or teaming_reports is None)
            )
        ):
            robot = await self._session.current_robot(robot)
        maps = await self._area_maps(robot, needs_names, smart_maps)
        if include_reports:
            dock_history, teaming_reports = await self._mission_reports(
                robot, dock_history, teaming_reports, mission=mission
            )
        detail = join_mission_details(
            mission,
            sku=robot.sku,
            smart_maps=maps,
            dock_history=dock_history,
            teaming_reports=teaming_reports,
        )
        (detail,) = await self._historical_names(
            robot, [detail], geometries, fetch=resolve_names == "historical"
        )
        return detail

    async def household_history(
        self,
        robots: Iterable[AccountRobot] | None = None,
        *,
        resolve_names: bool | Literal["historical"] = False,
        include_reports: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        dock_history: DockHistory | None = None,
        teaming_reports: Iterable[TeamingReport] | None = None,
        limit: HistoryLimit = MAX_HISTORY_REPORTS,
        omit_quickly_cancelled: bool = True,
    ) -> HouseholdHistory:
        """Read each robot's history window and merge it by report time.

        robots defaults to the account's current robots. limit applies
        independently to each robot. Entries keep their exact robot and
        duplicates. A robot request failure is recorded in failures while
        other robots remain available; partial is then true.

        A supplied robot-scoped dock history is reused only for that robot.
        Other robots fetch their own windows when include_reports is set.
        """
        limit = history_limit(
            limit, omit_quickly_cancelled=omit_quickly_cancelled
        )
        selected = await self.robots() if robots is None else tuple(robots)
        maps = None if smart_maps is None else tuple(smart_maps)
        teams = None if teaming_reports is None else tuple(teaming_reports)
        entries: list[HouseholdMission] = []
        failures: list[HouseholdHistoryFailure] = []
        for robot in selected:
            try:
                missions = await self.mission_history(
                    robot,
                    resolve_names=resolve_names,
                    include_reports=include_reports,
                    smart_maps=maps,
                    dock_history=(
                        dock_history
                        if dock_history is not None
                        and dock_history.robot_id in (None, robot.robot_id)
                        else None
                    ),
                    teaming_reports=teams,
                    limit=limit,
                    omit_quickly_cancelled=omit_quickly_cancelled,
                )
            except RoombaCloudError as exc:
                failures.append(HouseholdHistoryFailure(robot, exc))
                continue
            entries.extend(
                HouseholdMission(robot, mission) for mission in missions
            )
        entries.sort(key=lambda entry: entry.mission.reported_at, reverse=True)
        return HouseholdHistory(tuple(entries), tuple(failures))

    async def area_history(
        self,
        robot: AccountRobot,
        *,
        limit: HistoryLimit = MAX_HISTORY_REPORTS,
        resolve_names: bool | Literal["historical"] = False,
        smart_maps: Iterable[SmartMap] | None = None,
        geometries: Mapping[MapVersion, MapGeometry] | None = None,
        omit_quickly_cancelled: bool = True,
    ) -> AreaHistory:
        """Summarize reported room and zone visits, scoped to exact map revisions.

        Uses the same window and optional map lookups as mission_history().
        """
        missions = await self.mission_history(
            robot,
            limit=limit,
            resolve_names=resolve_names,
            geometries=geometries,
            smart_maps=smart_maps,
            omit_quickly_cancelled=omit_quickly_cancelled,
        )
        return AreaHistory.from_missions(missions)

    async def _historical_names(
        self,
        robot: AccountRobot,
        missions: list[Mission],
        geometries: Mapping[MapVersion, MapGeometry] | None,
        *,
        fetch: bool,
    ) -> list[Mission]:
        fetch = fetch and robot.capabilities.supports_persistent_maps is True
        if not fetch and not geometries:
            return missions
        names = HistoricalNames()
        result: list[Mission] = []
        for mission in missions:
            versions = dict.fromkeys(mission.unnamed_area_versions())
            for version in versions:
                if version in names.by_version:
                    continue
                floor = _supplied_geometry(geometries, robot, version)
                if floor is None and fetch:
                    try:
                        floor = await self.map_geometry(robot, version)
                    except CloudResponseError as exc:
                        if not exc.is_generic(404):
                            raise
                if floor is None:
                    names.by_version[version] = {}
                else:
                    names.add(floor)
            if any(names.by_version[v] for v in versions):
                mission = name_mission_areas(mission, names)
            result.append(mission)
        return result

    async def dock_history(
        self, robot: AccountRobot, *, max_reports: int | None = None
    ) -> DockHistory:
        """Read the app's default evacuation window or request a positive report count."""
        if max_reports is not None and (
            type(max_reports) is not int or max_reports <= 0
        ):
            raise ValueError("Expected a positive evacuation report count")
        if not robot.robot_id:
            raise ValueError("Expected a robot ID for evacuation history")
        query = f"robotId={quote(robot.robot_id, safe='')}"
        query += (
            "&maxAge=90"
            if max_reports is None
            else f"&maxReports={max_reports}"
        )
        response = await self._request("GET", robot, f"v1/evachistory?{query}")
        return parse_dock_history(
            cast("DockHistoryRecord", response.json()), robot_id=robot.robot_id
        )

    async def teaming_pairs(
        self,
    ) -> tuple[tuple[AccountRobot, AccountRobot], ...]:
        """Return supported (vacuum, mop) pairs from account capabilities.

        Both orders can be valid for Combo robots. This does not check
        current readiness or require an existing team configuration.
        """
        robots = await self.robots()
        return tuple(
            (vacuum, mop)
            for vacuum in robots
            for mop in robots
            if vacuum.can_lead_team(mop) is True
        )

    async def team_statuses(self) -> tuple[TeamSnapshot, ...]:
        """Read each eligible robot once and group its reports by supported pair.

        Uses the teaming gateway without opening MQTT connections.
        """
        reports: dict[str, UnnamedShadow] = {}
        snapshots: list[TeamSnapshot] = []
        for vacuum, mop in await self.teaming_pairs():
            for robot in (vacuum, mop):
                if robot.robot_id not in reports:
                    reports[robot.robot_id] = await self.teaming_shadow(robot)
            primary = reports[vacuum.robot_id]
            secondary = reports[mop.robot_id]
            snapshots.append(
                TeamSnapshot(
                    vacuum,
                    mop,
                    primary.current_state,
                    secondary.current_state,
                    primary.connectivity,
                    secondary.connectivity,
                )
            )
        return tuple(snapshots)

    async def teaming_shadow(
        self, robot: AccountRobot, *, smart_maps: Iterable[SmartMap] = ()
    ) -> UnnamedShadow:
        """Fetch the selected robot's reported snapshot through the teaming gateway.

        The snapshot may be stale or partial. No MQTT connection is opened.
        """
        path = f"v1/{robot_path_segment(robot.robot_id)}/team/status"
        response = await self._request("GET", robot, path)
        data = cast("_TeamingShadow", response.json())
        return parse_unnamed_shadow(
            data["shadow"],
            robot_id=robot.robot_id,
            sku=robot.sku,
            smart_maps=smart_maps,
        )

    async def teaming_configurations(
        self,
        robot: AccountRobot,
        *,
        resolve_names: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> list[TeamingConfiguration]:
        """Read actions in either role, optionally naming both robots' areas.

        Supply maps to skip map requests. Otherwise resolve_names fetches
        maps once per participating robot with mapped areas.
        """
        path = f"v1/{robot_path_segment(robot.robot_id)}/team"
        response = await self._request("GET", robot, path)
        actions = parse_teaming_configurations(
            cast("TeamConfigurationResponse", response.json()),
            robot_id=robot.robot_id,
        )

        if smart_maps is None:
            if not resolve_names:
                return actions
            owners = {a.primary_robot_id for a in actions if a.triggers}
            owners.update(
                a.secondary_robot_id
                for a in actions
                if a.secondary_command.needs_area_names(a.secondary_robot_id)
            )
            if not owners:
                return actions
            loaded: list[SmartMap] = []
            for participant in await self.robots():
                if participant.robot_id in owners:
                    loaded.extend(
                        await self._area_maps(participant, True, None)
                    )
            smart_maps = loaded
        maps = tuple(smart_maps)
        return [action.with_area_names(maps) for action in actions]

    async def start_teaming(
        self,
        primary: Cleaning,
        secondary: Cleaning,
        *,
        ignore_primary_failure: bool,
        controls: ControlClient | None = None,
    ) -> TeamingConfiguration:
        """Register a one-time mop action, then request the vacuum cleaning.

        Supply controls for the primary robot's MQTT connection or omit it
        to use the gateway. Acknowledgment does not confirm either cleaning.
        Failure or cancellation may leave the team registered or running.
        Check configurations and reports before attempting another start.
        """
        command = cleaning_command(primary)
        follow_up = cleaning_command(secondary)
        return await self._start_team(
            primary.robot,
            secondary.robot,
            command,
            follow_up,
            ignore_primary_failure=ignore_primary_failure,
            controls=controls,
        )

    async def _favorite_maps(
        self,
        favorites: Iterable[Favorite],
        robots: tuple[AccountRobot, ...],
        smart_maps: Iterable[SmartMap] | None,
        *,
        names_only: bool = False,
    ) -> Iterable[SmartMap]:
        if smart_maps is not None:
            return smart_maps
        targeted = {
            cmd.robot_id
            for favorite in favorites
            for cmd in favorite.commands
            if cmd.select_all is not True
            and (cmd.targets or (cmd.tag_ids and not names_only))
        }
        maps: list[SmartMap] = []
        for robot in robots:
            if robot.robot_id in targeted:
                maps.extend(await self.smart_maps(robot))
        return maps

    async def start_team_favorite(
        self,
        primary: AccountRobot,
        secondary: AccountRobot,
        favorite: Favorite,
        *,
        ignore_primary_failure: bool,
        smart_maps: Iterable[SmartMap] | None = None,
        controls: ControlClient | None = None,
    ) -> TeamingConfiguration:
        """Register the saved mop action before requesting the vacuum cleaning.

        Fetch current maps for targeted cleanings unless supplied. Check
        the team configuration and reports before retrying an interrupted request.
        """
        maps = await self._favorite_maps(
            (favorite,), (primary, secondary), smart_maps
        )
        if self._session is not None:
            primary = await self._session.current_robot(primary)
            secondary = await self._session.current_robot(secondary)
        command, follow_up = favorite_starts(
            favorite, (primary, secondary), maps
        )
        return await self._start_team(
            primary,
            secondary,
            command,
            follow_up,
            ignore_primary_failure=ignore_primary_failure,
            controls=controls,
        )

    async def _start_team(
        self,
        vacuum: AccountRobot,
        mop: AccountRobot,
        command: CommandPayload,
        follow_up: CommandPayload,
        *,
        ignore_primary_failure: bool,
        controls: ControlClient | None,
    ) -> TeamingConfiguration:
        if vacuum.can_lead_team(mop) is not True:
            raise ValueError(
                "Confirmed vacuum and mop teaming support is required"
            )
        if controls is not None:
            validate_thing_name(vacuum.robot_id)
        path = f"v1/{robot_path_segment(vacuum.robot_id)}/team"
        current = await self._request("GET", vacuum, path, members=(mop,))
        existing = parse_teaming_configurations(
            cast("TeamConfigurationResponse", current.json()),
            robot_id=vacuum.robot_id,
        )
        team_id = new_team_id({action.team_id for action in existing})
        requested: TeamAction = {
            "team_id": team_id,
            "cmd": follow_up,
            "ignore_primary_failure": ignore_primary_failure,
        }
        response = await self._post_teaming(
            vacuum,
            mop,
            "config",
            TeamingType.ONE_TIME,
            data=requested,
        )
        actions = parse_teaming_configurations(
            cast("TeamConfigurationResponse", response.json()),
            robot_id=vacuum.robot_id,
        )
        confirmed = confirm_team_action(
            actions,
            vacuum.robot_id,
            mop.robot_id,
            TeamingType.ONE_TIME,
            requested,
        )
        command = team_command(command, team_id)
        if controls is None:
            await self._request(
                "POST",
                vacuum,
                f"{path}/command",
                json={"command": remote_command(command)},
                members=(mop,),
            )
        else:
            await controls.publish_command(vacuum.robot_id, command)
        return confirmed

    async def schedule_teaming(
        self,
        primary: AccountRobot,
        entry: ScheduledCleaning,
        secondary: Cleaning,
        *,
        shadows: ShadowClient | None = None,
        ignore_primary_failure: bool,
    ) -> tuple[TeamingConfiguration, ...]:
        """Append a vacuum cleaning with one mop action per selected day.

        Returns the registered actions in Sunday-first order after shadow acceptance.
        The gateway can register mop actions even if the shadow update fails.
        Refresh the primary schedule and team configurations before retrying.
        Conflicting additions are rejected. Avoid concurrent edits to this pair.
        """
        if entry.favorite is not None:
            raise ValueError(
                "Single-robot favorites cannot link to a team schedule"
            )
        if not entry.repeats_weekly and len(entry.days) != 1:
            raise ValueError("Choose one day for a one-time team schedule")
        follow_up = cleaning_command(secondary)
        mop = secondary.robot
        if primary.can_lead_team(mop) is not True:
            raise ValueError(
                "Confirmed vacuum and mop teaming support is required"
            )
        if shadows is None:
            shadows, primary = await self._shadows(primary)
        snapshot = await shadows.schedule_snapshot(primary)
        version = shadow_version(snapshot)
        reported = snapshot["state"]["reported"]
        entries = read_entries(reported, robot_id=primary.robot_id)
        if entries is None:
            raise ValueError("Missing primary schedule")
        if any(conflicts_with(entry, previous) for previous in entries):
            raise ValueError("Conflicting primary schedule")
        path = f"v1/{robot_path_segment(primary.robot_id)}/team"
        current = await self._request("GET", primary, path, members=(mop,))
        used = {previous.team_id for previous in entries}
        data = existing_team_schedule(
            cast("TeamConfigurationResponse", current.json()),
            primary.robot_id,
            mop.robot_id,
            reserved=used,
        )
        assert data is not None
        ids = add_team_actions(
            data, entry, follow_up, ignore_primary_failure, used
        )
        change = append_team_schedule(primary, reported, entry, ids)
        response = await self._post_teaming(
            primary, mop, "config", TeamingType.SCHEDULED, data=data
        )
        actions = parse_teaming_configurations(
            cast("TeamConfigurationResponse", response.json()),
            robot_id=primary.robot_id,
        )
        confirmed = tuple(
            confirm_team_action(
                actions,
                primary.robot_id,
                mop.robot_id,
                TeamingType.SCHEDULED,
                requested,
            )
            for requested in data["schedule"]
        )
        await shadows.write_schedule(primary, change, version)
        return confirmed[-len(ids) :]

    async def set_recurring_teaming_enabled(
        self, primary: AccountRobot, secondary: AccountRobot, *, enabled: bool
    ) -> list[TeamingConfiguration]:
        """Switch the pair's recurring action and return the gateway's configurations.

        Refresh the primary's configurations after an uncertain response before retrying.
        """
        response = await self._post_teaming(
            primary,
            secondary,
            "config/enable",
            TeamingType.EVERY_TIME,
            enabled=enabled,
        )
        return parse_teaming_configurations(
            cast("TeamConfigurationResponse", response.json()),
            robot_id=primary.robot_id,
        )

    async def cancel_teaming(
        self,
        primary: AccountRobot,
        secondary: AccountRobot,
        action: TeamingConfiguration,
    ) -> None:
        """Request cancellation of one identified action. Check reports for the outcome."""
        if (action.primary_robot_id, action.secondary_robot_id) != (
            primary.robot_id,
            secondary.robot_id,
        ):
            raise ValueError(
                "Teaming action belongs to a different robot pair"
            )
        if not isinstance(action.team_id, str) or not action.team_id:
            raise ValueError("Cancellation requires a team ID")
        await self._post_teaming(
            primary, secondary, "cancel", action.kind, team_id=action.team_id
        )

    async def delete_teaming(
        self,
        primary: AccountRobot,
        secondary: AccountRobot,
        *,
        kind: TeamingType,
    ) -> None:
        """Remove the pair's entire one-time or recurring configuration by type."""
        if (
            kind is not TeamingType.ONE_TIME
            and kind is not TeamingType.EVERY_TIME
        ):
            raise ValueError("Expected a one-time or recurring configuration")
        await self._post_teaming(primary, secondary, "delete", kind)

    async def remove_scheduled_teaming(
        self,
        primary: AccountRobot,
        secondary: AccountRobot,
        action: TeamingConfiguration,
        *,
        shadows: ShadowClient | None = None,
    ) -> bool:
        """Remove one unlinked secondary action, preserving other actions for this pair.

        First unlink the primary schedule and wait for the robot to report it.
        Returns False if the action was already absent. The cloud list update
        is not atomic with the shadow read. Avoid concurrent schedule edits.
        """
        if (action.primary_robot_id, action.secondary_robot_id) != (
            primary.robot_id,
            secondary.robot_id,
        ):
            raise ValueError(
                "Teaming action belongs to a different robot pair"
            )
        if action.kind is not TeamingType.SCHEDULED or not action.team_id:
            raise ValueError("Expected a scheduled teaming action")
        path = f"v1/{robot_path_segment(primary.robot_id)}/team"
        response = await self._request(
            "GET", primary, path, members=(secondary,)
        )
        remaining = existing_team_schedule(
            cast("TeamConfigurationResponse", response.json()),
            primary.robot_id,
            secondary.robot_id,
            remove=action,
        )
        if remaining is None:
            return False
        if shadows is None:
            shadows, primary = await self._shadows(primary)
        snapshot = await shadows.schedule_snapshot(primary)
        schedule = parse_schedule(snapshot, robot_id=primary.robot_id)
        if schedule.entries_for_team(action) != ():
            raise ValueError("Primary schedule is missing or still linked")
        if remaining["schedule"]:
            await self._post_teaming(
                primary, secondary, "config", action.kind, data=remaining
            )
        else:
            await self._post_teaming(primary, secondary, "delete", action.kind)
        return True

    async def _post_teaming(
        self,
        primary: AccountRobot,
        secondary: AccountRobot,
        operation: Literal["config/enable", "cancel", "delete", "config"],
        kind: TeamingType,
        *,
        enabled: bool | None = None,
        team_id: str | None = None,
        data: TeamSchedule | TeamAction | None = None,
    ) -> httpx2.Response:
        if not secondary.robot_id or primary.robot_id == secondary.robot_id:
            raise ValueError("Expected two distinct robot IDs")
        path = f"v1/{robot_path_segment(primary.robot_id)}/team/{operation}"
        payload: _TeamingWrite = {
            "secondary_robot_id": secondary.robot_id,
            "teaming_type": kind.value,
        }
        if enabled is not None:
            payload["primary_robot_id"] = primary.robot_id
            payload["enable"] = enabled
        if team_id is not None:
            payload["team_id"] = team_id
        if data is not None:
            payload["teaming_data"] = data
        return await self._request(
            "POST", primary, path, members=(secondary,), json=payload
        )

    async def team_history(
        self,
        robot: AccountRobot,
        *,
        limit: HistoryLimit = MAX_HISTORY_REPORTS,
        resolve_names: bool | Literal["historical"] = False,
        omit_quickly_cancelled: bool = True,
    ) -> list[TeamRun]:
        """Join this robot's team reports to vacuum and mop missions.

        Preserves gateway order. The limit applies separately to each
        robot's mission history, independently of the team report window.
        """
        limit = history_limit(
            limit, omit_quickly_cancelled=omit_quickly_cancelled
        )
        reports = [
            report
            for report in await self.teaming_reports(robot)
            if robot.robot_id
            in (report.primary.robot_id, report.secondary_robot_id)
        ]
        if not reports:
            return []
        robots = {r.robot_id: r for r in await self.robots()}
        histories: dict[str, list[Mission]] = {}

        async def matches(
            reference: TeamingMission | None,
        ) -> tuple[Mission, ...] | None:
            if reference is None or reference.robot_id not in robots:
                return None
            key = reference.robot_id
            if key not in histories:
                histories[key] = await self.mission_history(
                    robots[key],
                    limit=limit,
                    resolve_names=resolve_names,
                    omit_quickly_cancelled=omit_quickly_cancelled,
                )
            return reference.matches(histories[key])

        return [
            TeamRun(
                report,
                robots.get(report.primary.robot_id),
                robots.get(report.secondary_robot_id)
                if report.secondary_robot_id
                else None,
                await matches(report.primary),
                await matches(report.secondary),
            )
            for report in reports
        ]

    async def teaming_reports(
        self, robot: AccountRobot
    ) -> list[TeamingReport]:
        """Fetch team runs and their robot-scoped mission references."""
        if self._session is not None:
            robot = await self._session.current_robot(robot)
        if robot.capabilities.supports_teaming is False:
            raise ValueError("Robot does not support teaming")
        return await self._read_teaming_reports(robot)

    async def _read_teaming_reports(
        self, robot: AccountRobot
    ) -> list[TeamingReport]:
        path = f"v1/{robot_path_segment(robot.robot_id)}/team/report"
        response = await self._request("GET", robot, path)
        return parse_teaming_reports(
            cast("TeamMissionResponse", response.json())
        )

    async def smart_maps(self, robot: AccountRobot) -> list[SmartMap]:
        """Fetch visible maps and any available active version details."""
        path = f"v1/{robot_path_segment(robot.robot_id)}/pmaps?visible=true&activeDetails=2"
        response = await self._request("GET", robot, path)
        return parse_smart_maps(
            cast("list[MapRecord]", response.json()), robot_id=robot.robot_id
        )

    async def resolve_floor(
        self,
        robot: AccountRobot,
        name: str,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> SmartMap:
        """Return this robot's floor with the exact name.

        Fetches visible maps unless smart_maps is supplied. Duplicate floor
        names raise AmbiguousTargetError with every matching SmartMap.
        """
        floors = (
            await self.smart_maps(robot) if smart_maps is None else smart_maps
        )
        return _resolve_floor(floors, name, robot_id=robot.robot_id)

    async def resolve_room(
        self,
        robot: AccountRobot,
        name: str,
        *,
        floor: SmartMap | str | None = None,
        smart_maps: Iterable[SmartMap] | None = None,
        preferences: CleaningPreferences | None = None,
    ) -> Room:
        """Return one room by exact name without guessing between duplicates.

        Fetches visible maps unless an explicit floor SmartMap or smart_maps
        is supplied. A floor may be a SmartMap or exact floor name. Without a
        floor, the name must be unique across the robot's floors; otherwise
        AmbiguousTargetError lists every Room candidate with its floor.
        """
        if isinstance(floor, SmartMap):
            floors: Iterable[SmartMap] = ()
        elif smart_maps is not None:
            floors = smart_maps
        else:
            floors = await self.smart_maps(robot)
        return _resolve_room(
            floors,
            name,
            floor=floor,
            robot_id=robot.robot_id,
            preferences=preferences,
        )

    async def resolve_zone(
        self,
        robot: AccountRobot,
        name: str,
        *,
        floor: SmartMap | str | None = None,
        smart_maps: Iterable[SmartMap] | None = None,
        preferences: CleaningPreferences | None = None,
    ) -> Zone:
        """Return one cleaning zone by exact name without guessing.

        Fetches visible maps unless an explicit floor SmartMap or smart_maps
        is supplied. A floor may be a SmartMap or exact floor name. Without a
        floor, the name must be unique across the robot's floors; otherwise
        AmbiguousTargetError lists every Zone candidate with its floor.
        """
        if isinstance(floor, SmartMap):
            floors: Iterable[SmartMap] = ()
        elif smart_maps is not None:
            floors = smart_maps
        else:
            floors = await self.smart_maps(robot)
        return _resolve_zone(
            floors,
            name,
            floor=floor,
            robot_id=robot.robot_id,
            preferences=preferences,
        )

    async def map_geometry(
        self, robot: AccountRobot, version: MapVersion | SmartMap
    ) -> MapGeometry:
        """Read a smart map or an explicit revision from a mission visit."""
        if isinstance(version, SmartMap):
            if not version.matches_robot(robot.robot_id):
                raise ValueError("Map does not belong to the selected robot")
            version = version.version
        if any(
            not part or part in (".", "..")
            for part in (version.map_id, version.version_id)
        ):
            raise ValueError("Invalid map or revision ID")
        path = (
            f"v1/{robot_path_segment(robot.robot_id)}/pmaps/"
            f"{quote(version.map_id, safe='')}/versions/"
            f"{quote(version.version_id, safe='')}/umf"
        )
        return await self._fetch_geometry(robot, path, version)

    async def _fetch_geometry(
        self, robot: AccountRobot, path: str, version: MapVersion | str
    ) -> MapGeometry:
        response = await self._request("GET", robot, path)
        try:
            return parse_map_geometry(
                cast("MapDocument", response.json()),
                robot_id=robot.robot_id,
                version=version,
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RoombaCloudServiceError(
                "Invalid spatial map response"
            ) from exc

    async def map_history(
        self,
        robot: AccountRobot,
        missions: Iterable[Mission] | None = None,
        *,
        geometries: Mapping[MapVersion, MapGeometry] | None = None,
    ) -> AsyncGenerator[MapGeometry]:
        """Yield distinct persistent revisions in first reported order.

        Uses mission_history() when missions are omitted. Fetches each
        missing revision on demand and retains only the version keys.
        Each snapshot identifies its own mission when reported. A shared
        revision does not assign its events to every referencing mission.
        Static maps and the separate robot inventory are excluded.
        """
        if missions is None:
            missions = await self.mission_history(robot)
        seen: set[MapVersion] = set()
        for mission in missions:
            if not robot.robot_id or mission.robot_id != robot.robot_id:
                raise ValueError("Mission must belong to the selected robot")
            for version in mission.maps or ():
                if version in seen:
                    continue
                seen.add(version)
                geometry = _supplied_geometry(geometries, robot, version)
                if geometry is None:
                    geometry = await self.map_geometry(robot, version)
                yield geometry

    async def mission_maps(
        self, robot: AccountRobot, mission: Mission
    ) -> dict[MapVersion, MapGeometry] | None:
        """Read each distinct persistent map revision listed by this mission.

        Visit revisions can differ from the mission's reported maps.
        None means the persistent map list was omitted. Static IDs and the
        separate robot inventory are excluded.
        """
        revisions = {
            item.version: item
            async for item in self.map_history(robot, (mission,))
        }
        return None if mission.maps is None else revisions

    async def mission_map(
        self,
        robot: AccountRobot,
        mission: Mission,
        *,
        width: int | None = None,
        height: int | None = None,
        kind: MissionMapKind = MissionMapKind.CLEAN,
        geometries: Mapping[MapVersion, MapGeometry] | None = None,
    ) -> MissionMap:
        """Fetch a mission map through Classic's capability-selected route.

        Pass geometries from mission_maps() to reuse persistent revisions.
        Missing versions are fetched once each in report order.
        Static V4 UMF uses the last reported v4maps ID. Rendered static
        maps require positive width and height. A request-only ID never
        triggers a download.
        HTTP 400 is preserved as an unavailable result with its status code.
        """
        if not robot.robot_id or mission.robot_id != robot.robot_id:
            raise ValueError("Mission must belong to the selected robot")
        result = MissionMap(
            route=MissionMapRoute.NONE,
            static_map_id=mission.static_map_id,
            requested_static_map_id=mission.requested_static_map_id,
            static_v4_map_ids=mission.static_v4_map_ids,
            revisions=None,
            geometry=None,
            rendered=None,
        )
        if not mission.has_associated_map:
            return result
        if self._session is not None:
            robot = await self._session.current_robot(robot)
        capabilities = robot.capabilities
        if capabilities.supports_persistent_maps and mission.maps:
            fetched: dict[MapVersion, MissionMapRevision] = {}
            for version in dict.fromkeys(mission.maps):
                geometry = _supplied_geometry(geometries, robot, version)
                if geometry is None:
                    try:
                        geometry = await self.map_geometry(robot, version)
                    except CloudResponseError as exc:
                        if not exc.is_generic(400):
                            raise
                        fetched[version] = MissionMapRevision(
                            version, None, exc.status_code
                        )
                        continue
                fetched[version] = MissionMapRevision(
                    version, geometry, run=join_mission_run(mission, geometry)
                )
            return replace(
                result,
                route=MissionMapRoute.PERSISTENT,
                revisions=tuple(fetched[version] for version in mission.maps),
            )

        static_id = mission.static_v4_map_id
        if capabilities.supports_static_umf_maps and static_id is not None:
            route = MissionMapRoute.STATIC_UMF
            selected = static_id
        elif capabilities.supports_static_maps and mission.static_map_id:
            route = MissionMapRoute.STATIC_RENDERED
            selected = mission.static_map_id
        else:
            return result

        if not selected or selected in (".", ".."):
            raise ValueError("Invalid static map ID")
        result = replace(result, route=route, map_id=selected)
        try:
            if route is MissionMapRoute.STATIC_UMF:
                path = f"v1/v4maps/{quote(selected, safe='')}/umf"
                geometry = await self._fetch_geometry(robot, path, selected)
                return replace(
                    result,
                    geometry=geometry,
                    run=join_mission_run(mission, geometry),
                )

            if width is None or height is None or width <= 0 or height <= 0:
                raise ValueError(
                    "Rendered mission maps require positive width and height"
                )
            if kind is MissionMapKind.WIFI:
                include, exclude, ignore = "wifi", "wifiLegend", "false"
            else:
                include, exclude, ignore = "", "", "true"
            path = (
                f"v1/map/{quote(selected, safe='')}/spatial/rendered"
                f"?maxWidth={width}&maxHeight={height}"
                f"&includeLayer={include}&excludeLayer={exclude}"
                f"&ignoreInvalidLayers={ignore}"
                f"&app_id={quote(self._app_id, safe='')}"
            )
            response = await self._request("GET", robot, path)
        except CloudResponseError as exc:
            if not exc.is_generic(400):
                raise
            return replace(result, status_code=exc.status_code)
        try:
            rendered = parse_rendered_mission_map(
                cast("RenderedMapResponse", response.json()),
                map_id=selected,
                kind=kind,
            )
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RoombaCloudServiceError(
                "Invalid mission map response"
            ) from exc
        return replace(result, rendered=rendered)

    async def clean_scores(
        self, smart_maps: Iterable[SmartMap]
    ) -> CleanScores:
        """Fetch room scores for one or more household maps in a single request."""
        maps = tuple(smart_maps)
        ids = dict.fromkeys(m.version.map_id for m in maps)
        if not ids or any(not key or "," in key for key in ids):
            raise ValueError("Expected map IDs without commas")
        query = ",".join(quote(key, safe="") for key in ids)
        response = await self._request(
            "GET", None, f"v1/pmaps/clean-score?pmap_id={query}"
        )
        return parse_clean_scores(
            cast("CleanScoreReport", response.json()), smart_maps=maps
        )

    async def time_estimates(self, robot: AccountRobot) -> list[TimeEstimate]:
        """Fetch cleaning estimates for this robot and its mapped areas."""
        path = f"v1/robots/{robot_path_segment(robot.robot_id)}/time-estimates"
        response = await self._request("GET", robot, path)
        return parse_time_estimates(
            cast("TimeEstimateReport", response.json()),
            robot_id=robot.robot_id,
        )

    async def _localized_content(
        self,
        robot: AccountRobot,
        resource: Literal["parts", "legacy_parts", "help"],
    ) -> httpx2.Response:
        country = self._country
        language = self._language_tag
        if country is None or not language:
            raise ValueError(
                "Localized content requires a country code and language tag"
            )
        if (
            not robot.sku
            or robot.sku in (".", "..")
            or language in (".", "..")
        ):
            raise ValueError("Invalid content SKU or language tag")
        base = (
            "https://integrate-prod-cn.iot.irobot.cn/content"
            if country == "CN"
            else "https://content-prod.iot.irobotapi.com"
        )
        # Android LocaleUtils uses the legacy Hebrew language code.
        tag = quote(language.replace("he", "iw"), safe="")
        target = f"{tag}/{country}/{quote(robot.sku, safe='')}"
        match resource:
            case "legacy_parts":
                path = f"v1/app/parts/{target}"
            case "parts":
                path = f"v2/{target}/parts"
            case "help":
                path = f"v2/help/{target}"
        return await public_get(self._http, f"{base}/{path}")

    async def help_catalog(self, robot: AccountRobot) -> HelpCatalog:
        """Fetch localized fault, readiness and service references for this SKU."""
        response = await self._localized_content(robot, "help")
        data: dict[str, object] = {**response.json()}
        return parse_help_catalog(data, sku=robot.sku)

    async def maintenance_thresholds(
        self, robot: AccountRobot
    ) -> list[MaintenanceThreshold]:
        """Fetch the legacy V1 catalog thresholds for the robot's SKU.

        The account client uses its configured country and app language.
        """
        response = await self._localized_content(robot, "legacy_parts")
        return parse_maintenance_thresholds(
            cast("MaintenanceThresholdReport", response.json())
        )

    async def maintenance_parts(
        self, robot: AccountRobot, *, include_life: bool = False
    ) -> list[MaintenancePart]:
        """Fetch localized V2 part guidance, optionally including robot counters.

        Set include_life to request the robot's part counters in a second call.
        Catalog entries without a matching counter retain life=None.
        """
        catalog = await self.maintenance_catalog(
            robot, include_life=include_life
        )
        return list(catalog.parts)

    async def maintenance_catalog(
        self, robot: AccountRobot, *, include_life: bool = False
    ) -> PartsCatalog:
        """Read localized parts and the product link, optionally with counters."""
        response = await self._localized_content(robot, "parts")
        data = cast("MaintenanceCatalog", response.json())
        counters = await self.part_life(robot) if include_life else ()
        return parse_parts_catalog(
            data, robot_id=robot.robot_id, counters=counters
        )

    async def maintenance_alerts(
        self, robot: AccountRobot, *, resolve_names: bool = True
    ) -> list[MaintenanceAlert]:
        """Return critical robot and dock counters in the reported order.

        Fetch localized guidance only for a nonempty result. Set
        resolve_names=False to skip the catalog. A missing catalog (404)
        leaves names and locations unknown.
        """
        critical = [
            life for life in await self.part_life(robot) if life.is_critical
        ]
        if not critical:
            return []
        parts: list[MaintenancePart] = []
        if resolve_names:
            try:
                parts = await self.maintenance_parts(robot)
            except CloudResponseError as exc:
                if not exc.is_generic(404):
                    raise
        return [
            MaintenanceAlert(
                life,
                tuple(
                    replace(part, life=life)
                    for part in parts
                    if part.part_id == life.part_id
                ),
            )
            for life in critical
        ]

    async def part_life(self, robot: AccountRobot) -> list[PartLife]:
        """Fetch the robot's reported maintenance counters."""
        response = await self._request("GET", robot, _parts_path(robot))
        return parse_part_life(
            cast("PartsResponse", response.json()), robot_id=robot.robot_id
        )

    async def reset_part(self, robot: AccountRobot, part: PartLife) -> None:
        """Reset one user-managed counter after servicing the part.

        Success acknowledges the request. Read part_life again to see the
        updated counter. On cancellation or failure, delivery may be uncertain.
        """
        if part.robot_id != robot.robot_id:
            raise ValueError("Part belongs to another robot")
        if not part.part_id:
            raise ValueError("Expected a part ID")
        if part.user_resettable is not True:
            raise ValueError("Part is not known to support user reset")
        await self._request(
            "POST",
            robot,
            _parts_path(robot),
            json={"parts": [{"part_id": part.part_id, "counter": 0}]},
        )

    async def households(self) -> list[Household]:
        """Fetch all households from the account gateway."""
        response = await self._request("GET", None, "v1/user/households")
        return parse_households(cast("list[HouseholdRecord]", response.json()))

    async def _household_report(
        self, household: Household
    ) -> HouseholdScheduleReport:
        response = await self._request(
            "GET", None, _household_schedule_path(household)
        )
        return {"household_schedules": response.json()["household_schedules"]}

    async def do_not_disturb_schedules(
        self, household: Household
    ) -> list[DoNotDisturbSchedule]:
        """Read household quiet periods in each robot's local time."""
        return parse_do_not_disturb_schedules(
            await self._household_report(household),
            household_id=household.household_id,
        )

    async def create_do_not_disturb_schedule(
        self, household: Household, entry: ScheduledDoNotDisturb
    ) -> str:
        """Schedule a quiet period for every household robot and return the group ID."""
        return await self._save_household_schedule(household, entry, None)

    async def replace_do_not_disturb_schedule(
        self,
        household: Household,
        schedule: DoNotDisturbSchedule,
        entry: ScheduledDoNotDisturb,
    ) -> None:
        """Replace a whole quiet period group using a current assignment."""
        await self._save_household_schedule(household, entry, schedule)

    async def delete_do_not_disturb_schedule(
        self, household: Household, schedule: DoNotDisturbSchedule
    ) -> None:
        """Delete this quiet period for every household robot."""
        existing_schedule_ids(household, schedule)
        await self._request(
            "DELETE", None, _schedule_group_path(household, schedule)
        )

    async def smart_clean_schedules(
        self, household: Household, *, favorites: Iterable[Favorite] = ()
    ) -> list[SmartCleanSchedule]:
        """Read cloud Smart Clean assignments, optionally resolving saved favorites."""
        return parse_smart_clean_schedules(
            await self._household_report(household),
            household_id=household.household_id,
            favorites=favorites,
        )

    async def create_smart_clean_schedule(
        self, household: Household, entry: ScheduledSmartClean
    ) -> str:
        """Create one assignment per household robot and return the group ID.

        The favorite determines the cleaning target. After an uncertain outcome,
        read smart_clean_schedules before retrying to avoid duplicate starts.
        """
        return await self._save_household_schedule(household, entry, None)

    async def replace_smart_clean_schedule(
        self,
        household: Household,
        schedule: SmartCleanSchedule,
        entry: ScheduledSmartClean,
    ) -> None:
        """Replace the entire household schedule using any one of its assignments.

        Use a recent household and schedule snapshot. Refresh after a timeout
        before retrying because the gateway may already have applied the change.
        """
        await self._save_household_schedule(household, entry, schedule)

    async def delete_smart_clean_schedule(
        self, household: Household, schedule: SmartCleanSchedule
    ) -> None:
        """Delete the entire household schedule while retaining the saved favorite."""
        existing_schedule_ids(household, schedule)
        await self._request(
            "DELETE", None, _schedule_group_path(household, schedule)
        )

    async def _save_household_schedule(
        self,
        household: Household,
        entry: ScheduledSmartClean | ScheduledDoNotDisturb,
        existing: SmartCleanSchedule | DoNotDisturbSchedule | None,
    ) -> str:
        if existing is None:
            response = await self._request(
                "POST",
                None,
                _household_schedule_path(household),
                json=household_schedule_payload(household, entry),
            )
            return created_schedule_id(
                cast("HouseholdScheduleGroup", response.json()), household
            )
        ids = existing_schedule_ids(household, existing)
        await self._request(
            "PUT",
            None,
            _schedule_group_path(household, existing),
            json=household_schedule_payload(
                household, entry, schedule_ids=ids
            ),
        )
        return existing.household_schedule_id

    async def favorites(
        self,
        *,
        resolve_names: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> list[Favorite]:
        """Read account favorites, optionally naming their rooms and zones.

        Fetch maps once per targeted robot. Explicit maps skip those requests.
        """
        response = await self._request("GET", None, _FAVORITES)
        records = cast("list[FavoriteRecord]", response.json())
        if smart_maps is not None:
            return parse_favorites(records, smart_maps=smart_maps)
        favorites = parse_favorites(records)
        if not resolve_names or not favorites:
            return favorites
        maps = tuple(
            await self._favorite_maps(
                favorites, await self.robots(), None, names_only=True
            )
        )
        return [favorite.with_area_names(maps) for favorite in favorites]

    async def smart_clean_recommendations(
        self, smart_maps: Iterable[SmartMap]
    ) -> list[Favorite]:
        """Return the first Smart Clean favorite per requested map, in input order.

        Maps without recommendations are omitted. A robot-specific map request
        selects that robot's favorite. Room names require matching map revisions.
        """
        maps = tuple(smart_maps)
        if not maps or any(not m.version.map_id for m in maps):
            raise ValueError("Expected at least one Smart Clean map ID")
        favorites = await self.favorites(smart_maps=maps)
        results: list[Favorite] = []
        for floor in maps:
            for favorite in favorites:
                data = favorite.smart_clean_data
                if data is None or data.map_id != floor.version.map_id:
                    continue
                if floor.requested_robot_id is not None:
                    if data.robot_id != floor.requested_robot_id:
                        continue
                elif floor.robot_ids is not None and not floor.matches_robot(
                    data.robot_id
                ):
                    continue
                results.append(favorite)
                break
        return results

    async def create_favorite(self, draft: FavoriteDraft) -> str:
        """Save a new favorite and return the ID assigned by the account gateway.

        A failed response can leave the outcome uncertain. Check favorites
        before attempting another creation.
        """
        return await self._save_favorite(_FAVORITES, draft, None)

    async def favorite_draft(
        self,
        favorite: Favorite,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> FavoriteDraft:
        """Make a local, editable copy. Use replace_favorite to save changes."""
        robots = await self.robots()
        maps = await self._favorite_maps((favorite,), robots, smart_maps)
        return FavoriteDraft.from_saved(favorite, robots, smart_maps=maps)

    async def replace_favorite(
        self, favorite: Favorite, draft: FavoriteDraft
    ) -> None:
        """Replace the name, color, display order and all commands of a saved favorite."""
        await self._save_favorite(_favorite_path(favorite), draft, favorite)

    async def delete_favorite(self, favorite: Favorite) -> None:
        """Delete the account favorite without modifying any robot schedules.

        Check RobotSchedule.entries_for_favorite before deletion to find linked
        cleanings. After an uncertain response, refresh favorites before retrying.
        """
        await self._request("DELETE", None, _favorite_path(favorite))

    async def _save_favorite(
        self, path: str, draft: FavoriteDraft, existing: Favorite | None
    ) -> str:
        payload = favorite_payload(draft, existing)
        response = await self._request(
            "POST" if existing is None else "PUT",
            None,
            path,
            json=payload,
            members=tuple(item.robot for item in draft.cleanings),
        )
        result = cast("dict[str, object]", response.json())
        if "favorite_id" not in result:
            raise ValueError("Missing saved favorite ID")
        favorite_id = saved_favorite_id(result["favorite_id"])
        if existing is not None and favorite_id != existing.favorite_id:
            raise ValueError(
                "Account gateway returned a different favorite ID"
            )
        return favorite_id

    async def _request(
        self,
        method: Literal["GET", "POST", "PUT", "DELETE"],
        robot: AccountRobot | None,
        path: str,
        *,
        json: object | None = None,
        members: tuple[AccountRobot, ...] = (),
    ) -> httpx2.Response:
        current = None
        if self._services is not None:
            current = self._services.deployments[
                self._services.current_deployment
            ]
            deployment = (
                current if robot is None else self._services.for_robot(robot)
            )
            gateway = deployment.authenticated_gateway
            if not gateway:
                raise RoombaCloudServiceError(
                    "No authenticated gateway for this deployment"
                )
            path = gateway_url(gateway, path)
        if self._session is not None and current is not None:
            request = httpx2.Request(method, path, json=json)
            return await self._session.send_signed(
                self._http,
                request,
                (robot, *members) if robot is not None else members,
                current.aws_region or "us-east-1",
            )
        if method == "GET":
            response = await self._http.get(path)
        else:
            response = await self._http.request(
                method, path, json=json, follow_redirects=False
            )
        if not response.is_success:
            raise gateway_error(response)
        return response
