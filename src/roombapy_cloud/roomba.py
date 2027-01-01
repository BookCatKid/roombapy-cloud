"""Account-scoped Classic cloud client."""

import asyncio
from calendar import Day
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Sequence,
)
from contextlib import AsyncExitStack, aclosing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from functools import partial
from typing import Literal, Self, Unpack, overload
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa

from ._broker import Broker
from ._cloud import Gateway
from .account import AccountRobot
from .actions import RobotActions, robot_actions
from .certificates import request_app_certificate
from .client import ShadowClient
from .commands import (
    AreaType,
    Cleaning,
    MissionCommand,
    PreparedCleaning,
    SelectionIssue,
    StaleSelectionError,
    prepare_cleaning,
    prepare_room_cleaning,
    require_persistent_maps,
    selected_areas,
)
from .controls import Control, ControlClient, RobotPreferences, SettingsMatch
from .dependencies import CleaningDependencies
from .discovery import (
    AppServices,
    MqttRoute,
    discover_app_services,
    system_country,
)
from .docks import DockControl, DockHistory
from .estimates import CleaningPreview, TimeEstimate, cleaning_preview
from .exceptions import (
    RoombaCloudConnectionError,
    RoombaCloudError,
    RoombaCloudServiceError,
)
from .favorites import Favorite, prepare_favorite
from .households import (
    DoNotDisturbSchedule,
    Household,
    SmartCleanSchedule,
    during_quiet_hours,
    parse_do_not_disturb_schedules,
    parse_smart_clean_schedules,
)
from .jobs import CurrentJob
from .lights import ChargingLightPattern
from .login import AppInfo, ClassicLogin, GigyaIdentity, password_identity
from .maintenance import PartLife
from .maps import Room, SmartMap, Zone
from .missions import MissionTimeline, prepare_area_estimate
from .modes import MissionPhase
from .pads import PadWetness, PassOverlap
from .planning import HouseholdPlan, HouseholdStart, robot_starts
from .preferences import CleaningPreferences
from .schedules import (
    ScheduledCleaning,
    ScheduledStart,
    ScheduleEntry,
    prepare_scheduled_cleaning,
    schedule_update,
    validate_schedule_time,
)
from .session import AccountSession
from .shadows import (
    BinDetection,
    CurrentState,
    MissionStatus,
    RobotConnectivity,
    RobotHardware,
    RobotIdentity,
    RobotLifetime,
    RobotSchedule,
    RobotServices,
    RobotSettings,
    RobotSoftware,
    projected_cleanings,
)
from .team_status import TeamSnapshot, watch_pair
from .teaming import TeamingConfiguration
from .voices import RobotVoice


def _mission_change(
    predicate: Callable[[MissionStatus], bool],
) -> Callable[[CurrentState, CurrentState], bool]:
    def matches(before: CurrentState, after: CurrentState) -> bool:
        old = before.mission
        new = after.mission
        return (
            new is not None
            and predicate(new)
            and (old is None or not predicate(old))
        )

    return matches


def _dock_change(
    control: DockControl,
) -> Callable[[CurrentState, CurrentState], bool]:
    def matches(before: CurrentState, after: CurrentState) -> bool:
        old = before.dock
        new = after.dock
        return (
            old is not None
            and new is not None
            and new.function_state(control) != old.function_state(control)
        )

    return matches


_RUNNING_CHANGE = _mission_change(
    lambda mission: mission.cleaning and mission.running
)
_PAUSED_CHANGE = _mission_change(lambda mission: mission.paused)
_RETURN_CHANGE = _mission_change(
    lambda mission: mission.returning or mission.phase is MissionPhase.CHARGING
)
_CONTROL_CHANGES: dict[
    Control, Callable[[CurrentState, CurrentState], bool]
] = {
    Control.START: _RUNNING_CHANGE,
    Control.SPOT: _RUNNING_CHANGE,
    Control.PAUSE: _PAUSED_CHANGE,
    Control.RESUME: _RUNNING_CHANGE,
    Control.DOCK: _RETURN_CHANGE,
}


@dataclass(frozen=True, slots=True)
class RobotUpdate:
    """Latest state or terminal service error for one account robot.

    coalesced counts earlier updates replaced while waiting for the caller.
    """

    robot: AccountRobot
    state: CurrentState | None
    error: RoombaCloudError | None
    coalesced: int


@dataclass(frozen=True, slots=True)
class FirmwareChange:
    """Two distinct versions observed on one robot, including downgrades.

    observed_at is when this client saw the change. The software snapshot
    has its own timestamp and optional last_updated_at. Neither establishes
    the exact installation time of this change.
    """

    robot_id: str
    previous_version: str
    new_version: str
    observed_at: datetime
    software: RobotSoftware


class RoombaCloudClient(Gateway):
    """Use one client for an account and all its Classic robots.

    Use as an async context manager or call connect and disconnect explicitly.
    Set country_code to override the system locale (US if unavailable).
    An injected HTTP client stays open. An identity callback replaces
    email and password.

    Commands and settings return None by default after broker receipt.
    Pass wait in seconds to request a fresh matching CurrentState or
    RobotSettings. None means no confirmation before timeout or shutdown,
    or that the settings already matched. A timeout can occur before
    sending or after delivery. Check the robot before retrying.
    """

    _app_private_key: rsa.RSAPrivateKey | None
    _app_certificate: str | None

    def __init__(
        self,
        email: str | None = None,
        password: str | None = None,
        *,
        country_code: str | None = None,
        http: httpx.AsyncClient | None = None,
        app: AppInfo | None = None,
        get_identity: Callable[[], Awaitable[GigyaIdentity]] | None = None,
        app_private_key: rsa.RSAPrivateKey | None = None,
        app_certificate: str | None = None,
    ) -> None:
        if get_identity is None:
            if not email or not password:
                raise ValueError("Email and password are required")
        elif email is not None or password is not None:
            raise ValueError("Supply credentials or an identity provider")
        self._app: AppInfo = app or AppInfo(
            str(uuid4()), "0.0.0", "en", "roombapy-cloud"
        )
        super().__init__(
            None,
            app_id=self._app.app_id,
            app_version=self._app.version,
            country_code=system_country()
            if country_code is None
            else country_code,
            language_tag=self._app.language,
            app_private_key=app_private_key,
            app_certificate=app_certificate,
        )
        self._email: str | None = email
        self._password: str | None = password
        self._identity: Callable[[], Awaitable[GigyaIdentity]] | None = (
            get_identity
        )
        self._provided_http: httpx.AsyncClient | None = http
        self._identity_provider: (
            Callable[[], Awaitable[GigyaIdentity]] | None
        ) = None
        self._lifecycle: asyncio.Lock = asyncio.Lock()
        self._resources: AsyncExitStack | None = None

    @property
    def connected(self) -> bool:
        """Whether the account session is open."""
        return self._resources is not None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        """Discover the regional gateway and authenticate once."""
        async with self._lifecycle:
            if self.connected:
                return
            async with AsyncExitStack() as stack:
                http = self._provided_http
                if http is None:
                    http = await stack.enter_async_context(httpx.AsyncClient())
                assert self._country is not None
                services = await discover_app_services(
                    self._country, http=http
                )
                gateway = services.deployments[
                    services.current_deployment
                ].public_gateway
                if not gateway:
                    raise RoombaCloudServiceError(
                        "Missing account login gateway"
                    )
                identity = self._identity
                if identity is None:
                    if services.identity is None:
                        raise RoombaCloudServiceError(
                            "Missing identity service"
                        )
                    assert self._email and self._password
                    identity = partial(
                        password_identity,
                        http,
                        services.identity,
                        self._email,
                        self._password,
                    )
                session = await stack.enter_async_context(
                    AccountSession(
                        ClassicLogin(http, gateway, self._app, identity)
                    )
                )
                await session.robots()
                certificate = session.app_certificate or self._app_certificate
                if certificate is None and self._app_private_key is not None:
                    certificate = await request_app_certificate(
                        http,
                        services=services,
                        app_id=self._app_id,
                        country_code=self._country,
                        private_key=self._app_private_key,
                        identity=await identity(),
                    )
                self._app_certificate = certificate
                self._identity_provider = identity
                self._session: AccountSession | None = session
                self._transport: httpx.AsyncClient | None = http
                self._services: AppServices | None = services
                self._resources = stack.pop_all()

    async def create_app_certificate(
        self,
        private_key: rsa.RSAPrivateKey | None = None,
        *,
        identity: GigyaIdentity | None = None,
    ) -> str:
        """Register this app installation's public key and cache its certificate.

        This calls Classic /CreateAppCertificate, which associates the public
        key with the account and app installation ID. Nothing is persisted by
        the library. Supply the same stable AppInfo and private key later, or
        pass the returned certificate as app_certificate to avoid recreating it.
        """
        if self._resources is None or self._services is None:
            raise RoombaCloudConnectionError("Account session is closed")
        key = private_key or self._app_private_key
        if key is None:
            raise ValueError("An app RSA private key is required")
        if identity is None:
            provider = self._identity_provider
            if provider is None:
                raise RoombaCloudConnectionError(
                    "Account identity is unavailable"
                )
            identity = await provider()
        certificate = await request_app_certificate(
            self._http,
            services=self._services,
            app_id=self._app_id,
            country_code="US" if self._country is None else self._country,
            private_key=key,
            identity=identity,
        )
        self._app_private_key = key
        self._app_certificate = certificate
        return certificate

    async def disconnect(self) -> None:
        """Release local resources without changing the remote account."""
        async with self._lifecycle:
            resources, self._resources = self._resources, None
            if resources is not None:
                self._transport = None
                self._session = None
                self._services = None
                self._identity_provider = None
                await resources.aclose()

    async def _controls(
        self, robot: AccountRobot
    ) -> tuple[ControlClient, AccountRobot]:
        broker, route, robot = await self._broker(robot)
        return broker.controls(route), robot

    def _command_reports[T](
        self,
        robot: AccountRobot,
        watch: Callable[[ShadowClient, AccountRobot], AsyncGenerator[T]],
    ) -> AsyncGenerator[tuple[ControlClient, AccountRobot, T]]:
        """Pair reports with the publisher and robot for that subscription."""
        session, route = self._robot_session(robot)

        async def reports(
            broker: Broker, target: AccountRobot, ended: asyncio.Future[None]
        ) -> AsyncGenerator[tuple[ControlClient, AccountRobot, T]]:
            controls = broker.controls(route)
            stream = watch(broker.shadows(route, ended), target)
            async with aclosing(stream):
                async for report in stream:
                    yield controls, target, report

        return session.watch(robot, route, reports)

    async def _confirm_state(
        self,
        robot: AccountRobot,
        wait: float,
        send: Callable[
            [ControlClient, AccountRobot, CurrentState], Awaitable[None]
        ],
        matches: Callable[[CurrentState, CurrentState], bool],
    ) -> CurrentState | None:
        baseline: CurrentState | None = None
        updates = self._command_reports(
            robot,
            lambda shadows, target: shadows.watch_current_state(
                target, resuming=baseline is not None
            ),
        )
        try:
            async with asyncio.timeout(wait), aclosing(updates):
                async for controls, target, current in updates:
                    if baseline is None:
                        baseline = current
                        await send(controls, target, baseline)
                    elif matches(baseline, current):
                        return current
                return None
        except TimeoutError:
            return None

    async def _write_settings(
        self,
        robot: AccountRobot,
        wait: float | None,
        send: Callable[
            [ControlClient, AccountRobot], Awaitable[SettingsMatch]
        ],
    ) -> RobotSettings | None:
        if wait is None:
            controls, target = await self._controls(robot)
            _ = await send(controls, target)
            return None
        return await self._write_from_settings(
            robot, wait, lambda controls, target, _: send(controls, target)
        )

    async def _write_from_settings(
        self,
        robot: AccountRobot,
        wait: float | None,
        send: Callable[
            [ControlClient, AccountRobot, RobotSettings],
            Awaitable[SettingsMatch],
        ],
    ) -> RobotSettings | None:
        if wait is None:
            broker, route, target = await self._broker(robot)
            baseline = await broker.shadows(route).settings(target)
            _ = await send(broker.controls(route), target, baseline)
            return None

        updates = self._command_reports(robot, ShadowClient.watch_settings)
        try:
            async with asyncio.timeout(wait), aclosing(updates):
                matches: SettingsMatch | None = None
                async for controls, target, current in updates:
                    if matches is None:
                        matches = await send(controls, target, current)
                        if matches(current):
                            return None
                    elif matches(current):
                        return current
                return None
        except TimeoutError:
            return None

    async def mission_timeline(
        self,
        robot: AccountRobot,
        *,
        timeout: float,
        resolve_names: bool = False,
        include_estimate: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        estimates: Iterable[TimeEstimate] | None = None,
    ) -> MissionTimeline:
        """Read the current timeline, optionally resolving mapped areas.

        Set include_estimate to fetch cleaning minutes left for a targeted
        mission, or supply estimates to calculate them locally.
        The timeout covers the timeline exchange only. A robot
        without a timeline may not reply. Map and estimate lookups follow
        the matching report and are separate HTTP reads.
        """
        return await self._read_timeline(
            await self._broker(robot),
            timeout=timeout,
            resolve_names=resolve_names,
            smart_maps=smart_maps,
            include_estimate=include_estimate or estimates is not None,
            estimates=estimates,
        )

    def _map_loader(
        self,
        robot: AccountRobot,
        resolve_names: bool,
        smart_maps: Iterable[SmartMap] | None,
    ) -> Callable[[], Awaitable[Iterable[SmartMap]]] | None:
        if smart_maps is not None or not resolve_names:
            return None
        return partial(self._area_maps, robot, True, None)

    async def _read_timeline(
        self,
        connection: tuple[Broker, MqttRoute, AccountRobot],
        *,
        timeout: float,
        resolve_names: bool,
        smart_maps: Iterable[SmartMap] | None,
        include_estimate: bool,
        estimates: Iterable[TimeEstimate] | None,
    ) -> MissionTimeline:
        broker, route, robot = connection
        timeline = await broker.controls(route).mission_timeline(
            robot,
            reports=broker.reports,
            timeout=timeout,
            smart_maps=() if smart_maps is None else smart_maps,
            load_maps=self._map_loader(robot, resolve_names, smart_maps),
        )
        if not include_estimate:
            return timeline
        estimate = prepare_area_estimate(timeline)
        if estimate is None:
            return timeline
        if estimates is None:
            estimates = await self.time_estimates(robot)
        result = estimate.calculate(estimates, at=datetime.now(UTC))
        return (
            timeline
            if result is None
            else replace(timeline, time_estimate=result)
        )

    async def current_job(
        self,
        robot: AccountRobot,
        *,
        timeout: float,
        state: CurrentState | None = None,
        resolve_names: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        include_estimate: bool = True,
        estimates: Iterable[TimeEstimate] | None = None,
    ) -> CurrentJob:
        """Read a current-job view without changing the robot.

        State is always returned, including when timeline support is absent or
        unknown. When timeline support is confirmed, request the timeline and
        optionally resolve area names and estimate remaining cleaning time.
        Supply state, smart_maps or estimates to reuse reports already fetched.
        The timeout covers the timeline exchange only.
        """
        if state is not None:
            if state.robot_id not in (None, robot.robot_id):
                raise ValueError("State belongs to another robot")
            if self._session is not None:
                robot = await self._session.current_robot(robot, live=True)
            supported = robot.capabilities.supports_mission_timeline
            if supported is not True:
                return CurrentJob(state, timeline_supported=supported)

        connection = await self._broker(robot)
        broker, route, robot = connection
        if state is None:
            state = await broker.shadows(route).current_state(robot)
        supported = robot.capabilities.supports_mission_timeline
        if supported is not True:
            return CurrentJob(state, timeline_supported=supported)
        timeline = await self._read_timeline(
            connection,
            timeout=timeout,
            resolve_names=resolve_names,
            smart_maps=smart_maps,
            include_estimate=include_estimate,
            estimates=estimates,
        )
        return CurrentJob(state, timeline, timeline_supported=supported)

    async def available_actions(
        self,
        robot: AccountRobot,
        *,
        state: CurrentState | None = None,
        settings: RobotSettings | None = None,
        cleaning: PreparedCleaning | None = None,
        parts: Iterable[PartLife] = (),
    ) -> RobotActions:
        """Report action availability without changing the robot.

        Reads current state and settings unless supplied. The result keeps
        both snapshots for reuse. Pass a prepared cleaning to include its
        region policies and pass consumable counters for reset checks.
        """
        if state is None or settings is None:
            shadows, robot = await self._shadows(robot)
            if state is None and settings is None:
                state, settings = await shadows.state_and_settings(robot)
            elif state is None:
                state = await shadows.current_state(robot)
            else:
                settings = await shadows.settings(robot)
        elif self._session is not None:
            robot = await self._session.current_robot(robot)
        return robot_actions(
            robot, state, settings, cleaning=cleaning, parts=parts
        )

    async def state(self, robot: AccountRobot) -> CurrentState:
        """Read the latest reported state for this robot."""
        shadows, robot = await self._shadows(robot)
        return await shadows.current_state(robot)

    async def states(
        self, robots: Iterable[AccountRobot] | None = None
    ) -> tuple[RobotUpdate, ...]:
        """Read one state per selected robot in account or supplied order.

        Service failures are returned beside successful snapshots.
        No watch stream is opened and coalesced is always zero.
        """
        selected = await self.robots() if robots is None else tuple(robots)
        results: list[RobotUpdate] = []
        for robot in selected:
            try:
                state = await self.state(robot)
            except RoombaCloudError as exc:
                results.append(RobotUpdate(robot, None, exc, 0))
            else:
                results.append(RobotUpdate(robot, state, None, 0))
        return tuple(results)

    async def settings(self, robot: AccountRobot) -> RobotSettings:
        shadows, robot = await self._shadows(robot)
        return await shadows.settings(robot)

    async def connectivity(self, robot: AccountRobot) -> RobotConnectivity:
        shadows, robot = await self._shadows(robot)
        return await shadows.connectivity(robot)

    async def services(self, robot: AccountRobot) -> RobotServices:
        """Read service flags including permission for Remote Check In."""
        shadows, robot = await self._shadows(robot)
        return await shadows.services(robot)

    async def identity(self, robot: AccountRobot) -> RobotIdentity:
        """Read the robot's reported SKUs and capabilities."""
        shadows, robot = await self._shadows(robot)
        return await shadows.identity(robot)

    async def hardware(self, robot: AccountRobot) -> RobotHardware:
        shadows, robot = await self._shadows(robot)
        return await shadows.hardware(robot)

    async def software(self, robot: AccountRobot) -> RobotSoftware:
        shadows, robot = await self._shadows(robot)
        return await shadows.software(robot)

    async def last_command(
        self,
        robot: AccountRobot,
        *,
        software: RobotSoftware | None = None,
        resolve_names: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> MissionCommand | None:
        """Read the last reported request, optionally naming its targets.

        Supply a software snapshot to avoid another shadow read. The
        reported command alone does not establish that a mission started.
        """
        if software is None:
            shadows, robot = await self._shadows(robot)
            command = await shadows.last_command(robot)
        else:
            if software.robot_id not in (None, robot.robot_id):
                raise ValueError("Software report belongs to another robot")
            command = software.last_command
        if command is None or (smart_maps is None and not resolve_names):
            return command
        if not command.needs_area_names(robot.robot_id):
            return command
        if smart_maps is None:
            if software is not None and self._session is not None:
                robot = await self._session.current_robot(robot)
            smart_maps = await self._area_maps(robot, resolve_names, None)
        return command.with_area_names(smart_maps, robot_id=robot.robot_id)

    async def lifetime(
        self,
        robot: AccountRobot,
        *,
        include_reports: bool = False,
        dock_history: DockHistory | None = None,
    ) -> RobotLifetime:
        """Read robot totals, optionally filling a missing evacuation count.

        Set include_reports to fetch dock history when needed and supported.
        Pass a previous dock_history result to reuse that window.
        """
        shadows, robot = await self._shadows(robot)
        totals = await shadows.lifetime(robot)
        return await self._lifetime_reports(
            robot, totals, include_reports, dock_history
        )

    async def _lifetime_reports(
        self,
        robot: AccountRobot,
        totals: RobotLifetime,
        include_reports: bool,
        history: DockHistory | None,
    ) -> RobotLifetime:
        if history is not None:
            return totals.with_dock_history(history)
        if (
            include_reports
            and totals.robot_evacuations is None
            and robot.supports_dock_evacuation_history
        ):
            return totals.with_dock_history(await self.dock_history(robot))
        return totals

    async def schedule(
        self,
        robot: AccountRobot,
        *,
        resolve_names: bool = False,
        include_hold: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> RobotSchedule:
        """Read local start times, optionally naming areas on matching maps.

        Shared shadows include the reported hold. Set include_hold to fetch
        it on robots with separate settings as well.
        """
        shadows, robot = await self._shadows(robot)
        schedule = await shadows.schedule(robot, include_hold=include_hold)
        if not schedule.needs_area_names:
            return schedule
        maps = await self._area_maps(robot, resolve_names, smart_maps)
        return schedule.with_area_names(maps) if maps else schedule

    async def upcoming_cleanings(
        self,
        robot: AccountRobot,
        *,
        after: datetime | None = None,
        until: datetime | None = None,
        resolve_names: bool = False,
        include_quiet_hours: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> tuple[ScheduledStart, ...] | None:
        """Return projected starts strictly after the given instant or now.

        Omit until for one start per entry. With an aware until, include
        weekly matches before it and at most one candidate per one-time
        entry. Both occurrences of repeated local times are shown.
        A hold or no enabled entries gives an empty tuple. Missing reports
        can give None. Set include_quiet_hours to flag starts during
        household Do Not Disturb periods without rescheduling them.
        """
        shadows, robot = await self._shadows(robot)
        active, state = await shadows.active_schedule(robot)
        starts = projected_cleanings(
            active,
            state,
            after if after is not None else datetime.now(UTC),
            until,
        )
        if not starts:
            return starts
        if (resolve_names or smart_maps is not None) and any(
            start.entry.needs_area_names for start in starts
        ):
            maps = tuple(
                await self._area_maps(robot, resolve_names, smart_maps)
            )
            named = {
                entry: entry.with_area_names(maps)
                for entry in dict.fromkeys(start.entry for start in starts)
            }
            starts = tuple(
                replace(start, entry=named[start.entry]) for start in starts
            )
        if not include_quiet_hours:
            return starts
        periods: list[DoNotDisturbSchedule] = []
        for household in await self.households():
            if robot.robot_id in household.robot_ids:
                periods.extend(await self.do_not_disturb_schedules(household))
        return tuple(
            replace(
                start,
                during_quiet_hours=during_quiet_hours(
                    periods, robot.robot_id, start.starts_at
                ),
            )
            for start in starts
        )

    async def household_plan(
        self,
        household: Household,
        *,
        after: datetime | None = None,
        until: datetime | None = None,
        favorites: Iterable[Favorite] = (),
        smart_maps: Iterable[SmartMap] = (),
    ) -> HouseholdPlan:
        """Combine robot starts, Smart Clean assignments, quiet hours and teams.

        Uses the same exclusive bounds as upcoming_cleanings. One-time
        assignments lack a date and are returned separately. A robot
        schedule hold applies only to that robot's stored starts.
        """
        if after is None:
            after = datetime.now(UTC)
        if after.utcoffset() is None or (
            until is not None and until.utcoffset() is None
        ):
            raise ValueError("Expected a timezone-aware instant")
        after = after.astimezone(UTC)
        report = await self._household_report(household)
        periods = tuple(
            parse_do_not_disturb_schedules(
                report, household_id=household.household_id
            )
        )
        assignments = parse_smart_clean_schedules(
            report, household_id=household.household_id, favorites=favorites
        )
        robots = {r.robot_id: r for r in await self.robots()}
        maps = tuple(smart_maps)
        starts: list[HouseholdStart] = []
        undated: list[ScheduleEntry | SmartCleanSchedule] = []
        unavailable: list[str] = []
        for key in household.robot_ids:
            robot = robots.get(key)
            if robot is None:
                unavailable.append(key)
                continue
            entries: list[ScheduleEntry | SmartCleanSchedule] = [
                item
                for item in assignments
                if item.robot_id == key and item.enabled
            ]
            shadows, robot = await self._shadows(robot)
            active, clock = await shadows.active_schedule(
                robot,
                smart_maps=maps,
                require_clock=any(item.repeats_weekly for item in entries),
            )
            if active is not None:
                entries.extend(active)
            undated.extend(item for item in entries if not item.repeats_weekly)
            weekly = [item for item in entries if item.repeats_weekly]
            if clock is None or clock.local_time_at(after) is None:
                if weekly or active is None:
                    unavailable.append(key)
                continue
            if active is None:
                unavailable.append(key)
            teams: tuple[TeamingConfiguration, ...] = ()
            if any(
                isinstance(item, ScheduleEntry) and item.team_id is not None
                for item in weekly
            ):
                teams = tuple(await self.teaming_configurations(robot))
            starts.extend(
                robot_starts(
                    robot, clock, weekly, teams, periods, after, until
                )
            )
        starts.sort(key=lambda start: start.starts_at)
        return HouseholdPlan(
            tuple(starts), tuple(undated), periods, tuple(unavailable)
        )

    async def cleaning_dependencies(
        self,
        *,
        favorites: Iterable[Favorite] | None = None,
        schedules: Iterable[RobotSchedule] = (),
    ) -> CleaningDependencies:
        """Collect account links once for local affected_by() previews.

        Supply previously fetched favorites or schedules to reuse them.
        Unknown capabilities, absent reports and pending schedule changes
        are listed separately. Daily schedules cannot link mapped actions.
        """
        robots = await self.robots()
        saved = tuple(
            await self.favorites() if favorites is None else favorites
        )
        known = {s.robot_id: s for s in schedules}
        entries: list[ScheduleEntry] = []
        teams: list[TeamingConfiguration] = []
        smart_clean: list[SmartCleanSchedule] = []
        unchecked_schedules: list[AccountRobot] = []
        unchecked_teams: list[AccountRobot] = []
        participants = {
            r.robot_id for r in robots if r.capabilities.supports_teaming
        }
        for robot in robots:
            schedule = known.get(robot.robot_id)
            multiple = robot.capabilities.supports_multiple_schedules
            if schedule is None and multiple:
                schedule = await self.schedule(robot)
            if schedule is not None and schedule.entries is not None:
                entries.extend(schedule.entries)
                if schedule.change_pending:
                    unchecked_schedules.append(robot)
            elif multiple is not False:
                unchecked_schedules.append(robot)

            if robot.capabilities.supports_teaming is None:
                unchecked_teams.append(robot)
            elif robot.robot_id in participants:
                # Each account pair appears in both participants' reports.
                teams.extend(
                    team
                    for team in await self.teaming_configurations(robot)
                    if team.primary_robot_id == robot.robot_id
                    or team.primary_robot_id not in participants
                )

        for household in await self.households():
            smart_clean.extend(
                await self.smart_clean_schedules(household, favorites=saved)
            )
        return CleaningDependencies(
            saved,
            tuple(entries),
            tuple(smart_clean),
            tuple(teams),
            tuple(unchecked_schedules),
            tuple(unchecked_teams),
        )

    async def unlink_schedule_favorite(
        self, robot: AccountRobot, favorite: Favorite
    ) -> int:
        shadows, robot = await self._shadows(robot)
        return await shadows.unlink_schedule_favorite(robot, favorite)

    async def unlink_schedule_team(
        self, robot: AccountRobot, action: TeamingConfiguration
    ) -> int:
        shadows, robot = await self._shadows(robot)
        return await shadows.unlink_schedule_team(robot, action)

    async def watch(self, robot: AccountRobot) -> AsyncGenerator[CurrentState]:
        """Yield a snapshot followed by reported changes until disconnected.

        After connection loss or authorization renewal, an established
        watch resumes with a fresh snapshot. Reconnection failures propagate.
        """
        async with aclosing(self._watch_states(robot)) as updates:
            async for _, state in updates:
                yield state

    def _watch_states(
        self, robot: AccountRobot
    ) -> AsyncGenerator[tuple[AccountRobot, CurrentState]]:
        resuming = False

        async def stream(
            shadows: ShadowClient, target: AccountRobot
        ) -> AsyncGenerator[tuple[AccountRobot, CurrentState]]:
            nonlocal resuming
            updates = shadows.watch_current_state(target, resuming=resuming)
            async with aclosing(updates):
                async for state in updates:
                    resuming = True
                    yield target, state

        return self._watch(robot, stream)

    async def watch_all(self) -> AsyncGenerator[RobotUpdate]:
        """Follow the current inventory, buffering one latest result per robot.

        A removed robot's stream ends. A service failure is reported for
        that robot while the other streams continue. Reopen to include
        newly added robots. Close the iterator when leaving it early.
        """
        robots = await self.robots()
        pending: dict[str, RobotUpdate] = {}
        ready: asyncio.Queue[str | asyncio.Task[None]] = asyncio.Queue()

        def offer(
            robot: AccountRobot,
            state: CurrentState | None,
            error: RoombaCloudError | None,
        ) -> None:
            key = robot.robot_id
            previous = pending.get(key)
            if previous is None:
                ready.put_nowait(key)
            pending[key] = RobotUpdate(
                robot,
                state,
                error,
                0 if previous is None else previous.coalesced + 1,
            )

        async def follow(robot: AccountRobot) -> None:
            try:
                async with aclosing(self._watch_states(robot)) as stream:
                    async for robot, state in stream:
                        offer(robot, state, None)
            except RoombaCloudError as exc:
                offer(robot, None, exc)

        tasks = {asyncio.create_task(follow(robot)) for robot in robots}
        for task in tasks:
            task.add_done_callback(ready.put_nowait)
        try:
            while tasks and self.connected:
                item = await ready.get()
                if isinstance(item, str):
                    yield pending.pop(item)
                else:
                    tasks.remove(item)
                    item.result()
        finally:
            for task in tasks:
                _ = task.cancel()
            _ = await asyncio.gather(*tasks, return_exceptions=True)

    def watch_team(
        self, vacuum: AccountRobot, mop: AccountRobot
    ) -> AsyncGenerator[TeamSnapshot]:
        """Yield both initial states, then update the pair as either robot changes."""
        if vacuum.can_lead_team(mop) is not True:
            raise ValueError(
                "Confirmed vacuum and mop teaming support is required"
            )
        return watch_pair(vacuum, mop, self.watch(vacuum), self.watch(mop))

    def watch_settings(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotSettings]:
        return self._watch(robot, ShadowClient.watch_settings)

    def watch_connectivity(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotConnectivity]:
        return self._watch(robot, ShadowClient.watch_connectivity)

    def watch_services(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotServices]:
        """Follow reported service flags, including changes after renewal."""
        return self._watch(robot, ShadowClient.watch_services)

    def watch_identity(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotIdentity]:
        """Follow identity reports independently of the account inventory."""
        return self._watch(robot, ShadowClient.watch_identity)

    def watch_hardware(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotHardware]:
        return self._watch(robot, ShadowClient.watch_hardware)

    def watch_software(
        self,
        robot: AccountRobot,
        *,
        resolve_names: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> AsyncGenerator[RobotSoftware]:
        """Watch software and name command targets on demand once per connection."""
        supplied = () if smart_maps is None else tuple(smart_maps)

        def watch(
            shadows: ShadowClient, target: AccountRobot
        ) -> AsyncGenerator[RobotSoftware]:
            return shadows.watch_software(
                target,
                smart_maps=supplied,
                load_maps=self._map_loader(target, resolve_names, smart_maps),
            )

        return self._watch(robot, watch)

    async def watch_firmware_changes(
        self, robot: AccountRobot
    ) -> AsyncGenerator[FirmwareChange]:
        """Yield changes after the first reported version on this subscription.

        Missing versions leave the last observation intact. A change across
        a reconnect can span several installations. No history is persisted.
        """
        previous = None
        async with aclosing(self.watch_software(robot)) as reports:
            async for report in reports:
                version = report.version
                if version is None:
                    continue
                if previous is not None and previous != version:
                    yield FirmwareChange(
                        robot.robot_id,
                        previous,
                        version,
                        datetime.now(UTC),
                        report,
                    )
                previous = version

    def watch_lifetime(
        self,
        robot: AccountRobot,
        *,
        include_reports: bool = False,
        dock_history: DockHistory | None = None,
    ) -> AsyncGenerator[RobotLifetime]:
        """Yield totals as runtime or statistics reports arrive.

        Named shadows update independently. Each total retains both snapshot
        times. With include_reports, load missing dock history at most once
        per connection. Supplied history is reused across connections.
        """

        async def watch(
            shadows: ShadowClient, target: AccountRobot
        ) -> AsyncGenerator[RobotLifetime]:
            history = dock_history
            async with aclosing(shadows.watch_lifetime(target)) as updates:
                async for totals in updates:
                    result = await self._lifetime_reports(
                        target, totals, include_reports, history
                    )
                    history = result.dock_history
                    yield result

        return self._watch(robot, watch)

    def watch_schedule(
        self,
        robot: AccountRobot,
        *,
        resolve_names: bool = False,
        include_hold: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> AsyncGenerator[RobotSchedule]:
        """Watch reported schedules and pending changes.

        Set include_hold to follow the separate hold on named shadows.
        Hold updates retain the schedule version. Resolve names once per
        connection unless maps are supplied.
        """
        supplied = () if smart_maps is None else tuple(smart_maps)

        def watch(
            shadows: ShadowClient, target: AccountRobot
        ) -> AsyncGenerator[RobotSchedule]:
            return shadows.watch_schedule(
                target,
                include_hold=include_hold,
                smart_maps=supplied,
                load_maps=self._map_loader(target, resolve_names, smart_maps),
            )

        return self._watch(robot, watch)

    def _watch[T](
        self,
        robot: AccountRobot,
        stream: Callable[[ShadowClient, AccountRobot], AsyncGenerator[T]],
    ) -> AsyncGenerator[T]:
        session, route = self._robot_session(robot)
        return session.watch(
            robot,
            route,
            lambda broker, target, ended: stream(
                broker.shadows(route, ended), target
            ),
        )

    @overload
    async def send_command(
        self,
        robot: AccountRobot,
        command: Control,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def send_command(
        self,
        robot: AccountRobot,
        command: Literal[
            Control.START,
            Control.SPOT,
            Control.PAUSE,
            Control.RESUME,
            Control.DOCK,
        ],
        *,
        wait: float | None,
    ) -> CurrentState | None: ...

    async def send_command(
        self,
        robot: AccountRobot,
        command: Control,
        *,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Send once and await broker receipt.

        Return None by default. With wait in seconds, return a fresh
        matching state or None if unconfirmed. FIND and STOP have no
        observable confirmation and must be sent without wait.
        """
        if wait is None:
            controls, robot = await self._controls(robot)
            await controls.send(robot.robot_id, command)
            return None
        if command not in _CONTROL_CHANGES:
            raise ValueError(
                "This control has no reported mission state change"
            )
        return await self._confirm_state(
            robot,
            wait,
            lambda controls, target, _: controls.send(
                target.robot_id, command
            ),
            _CONTROL_CHANGES[command],
        )

    @overload
    async def pause(
        self, robot: AccountRobot, *, wait: None = None
    ) -> None: ...

    @overload
    async def pause(
        self, robot: AccountRobot, *, wait: float
    ) -> CurrentState | None: ...

    async def pause(
        self, robot: AccountRobot, *, wait: float | None = None
    ) -> CurrentState | None:
        """Pause the current mission."""
        return await self.send_command(robot, Control.PAUSE, wait=wait)

    @overload
    async def resume(
        self, robot: AccountRobot, *, wait: None = None
    ) -> None: ...

    @overload
    async def resume(
        self, robot: AccountRobot, *, wait: float
    ) -> CurrentState | None: ...

    async def resume(
        self, robot: AccountRobot, *, wait: float | None = None
    ) -> CurrentState | None:
        """Resume a paused mission."""
        return await self.send_command(robot, Control.RESUME, wait=wait)

    async def stop(self, robot: AccountRobot) -> None:
        """Stop the current mission."""
        await self.send_command(robot, Control.STOP)

    @overload
    async def dock(
        self, robot: AccountRobot, *, wait: None = None
    ) -> None: ...

    @overload
    async def dock(
        self, robot: AccountRobot, *, wait: float
    ) -> CurrentState | None: ...

    async def dock(
        self, robot: AccountRobot, *, wait: float | None = None
    ) -> CurrentState | None:
        """Request a return to the dock."""
        return await self.send_command(robot, Control.DOCK, wait=wait)

    async def find(self, robot: AccountRobot) -> None:
        """Request a locating sound."""
        await self.send_command(robot, Control.FIND)

    @overload
    async def spot(
        self, robot: AccountRobot, *, wait: None = None
    ) -> None: ...

    @overload
    async def spot(
        self, robot: AccountRobot, *, wait: float
    ) -> CurrentState | None: ...

    async def spot(
        self, robot: AccountRobot, *, wait: float | None = None
    ) -> CurrentState | None:
        """Request spot cleaning at the current position."""
        return await self.send_command(robot, Control.SPOT, wait=wait)

    @overload
    async def send_dock_command(
        self,
        robot: AccountRobot,
        command: DockControl,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def send_dock_command(
        self,
        robot: AccountRobot,
        command: DockControl,
        *,
        wait: float,
    ) -> CurrentState | None: ...

    async def send_dock_command(
        self,
        robot: AccountRobot,
        command: DockControl,
        *,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Request a dock action. With wait, look for a change in its function state."""
        if wait is None:
            broker, route, robot = await self._broker(robot)
            state = await broker.shadows(route).current_state(robot)
            await broker.controls(route).send_dock(state, command)
            return None
        return await self._confirm_state(
            robot,
            wait,
            lambda controls, _, state: controls.send_dock(state, command),
            _dock_change(command),
        )

    @overload
    async def start(
        self,
        robot: AccountRobot,
        *,
        preferences: CleaningPreferences | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def start(
        self,
        robot: AccountRobot,
        *,
        preferences: CleaningPreferences | None = None,
        wait: float,
    ) -> CurrentState | None: ...

    async def start(
        self,
        robot: AccountRobot,
        *,
        preferences: CleaningPreferences | None = None,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Clean the whole home with optional settings for this run."""
        return await self.execute_selection(
            robot, Cleaning.for_home(robot, preferences=preferences), wait=wait
        )

    async def start_mapping_run(
        self,
        robot: AccountRobot,
        smart_map: SmartMap | None = None,
        *,
        enable_map_learning: bool = False,
        clean: bool = False,
    ) -> None:
        """Request a mapping run on a robot with persistent maps.

        Pass a map at 100% adjusted learning for one additional run on
        its active revision. Set clean=True to vacuum during that run on
        robots without mopping. This leaves learning preferences unchanged.

        Without a map, learning must already be enabled. Passing
        enable_map_learning=True requests a persistent change first.
        Learning may remain enabled even if the mapping request fails.
        """
        if clean and smart_map is None:
            raise ValueError("Cleaning during mapping requires a map")
        session, route = self._robot_session(robot)
        broker, robot = await session.broker(
            robot, route, check=require_persistent_maps
        )
        if smart_map is None and not enable_map_learning:
            settings = await broker.shadows(route).settings(robot)
            if settings.map_learning_allowed is not True:
                raise ValueError(
                    "Map learning is disabled or unknown. Pass "
                    + "enable_map_learning=True to enable it."
                )
        await broker.controls(route).start_mapping_run(
            robot,
            smart_map=smart_map,
            enable_map_learning=enable_map_learning,
            clean=clean,
        )

    async def skip(self, robot: AccountRobot) -> None:
        controls, robot = await self._controls(robot)
        await controls.skip(robot)

    @overload
    async def start_favorite(
        self,
        robot: AccountRobot,
        favorite: Favorite,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def start_favorite(
        self,
        robot: AccountRobot,
        favorite: Favorite,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float,
    ) -> CurrentState | None: ...

    async def start_favorite(
        self,
        robot: AccountRobot,
        favorite: Favorite,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Run a saved cleaning. Fetch current maps for targeted favorites."""
        return await self.execute_selection(
            robot, favorite, smart_maps=smart_maps, wait=wait
        )

    async def prepare_selection(
        self,
        robot: AccountRobot,
        selection: Cleaning | Favorite | ScheduledCleaning | PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> PreparedCleaning:
        """Resolve one typed cleaning selection to its exact command.

        Whole-home and ordered mixed-target Cleaning selections use their
        embedded selection and map revision. Targeted favorites fetch current
        maps unless supplied. ScheduledCleaning applies the same schedule
        format, favorite and preference checks as schedule writes. The result
        carries the exact payload, map revision, targets and preferences shared
        by preview_selection and execute_selection.
        """
        if isinstance(selection, (Cleaning, PreparedCleaning)):
            if (
                not robot.robot_id
                or selection.robot.robot_id != robot.robot_id
            ):
                raise ValueError("Cleaning selection belongs to another robot")
            if isinstance(selection, PreparedCleaning):
                return selection
            return prepare_cleaning(selection)
        maps = (
            await self._favorite_maps((selection,), (robot,), smart_maps)
            if isinstance(selection, Favorite)
            else await self._schedule_maps(robot, (selection,), smart_maps)
        )
        if self._session is not None:
            robot = await self._session.current_robot(robot, live=True)
        if isinstance(selection, Favorite):
            return prepare_favorite(selection, robot, maps)
        return prepare_scheduled_cleaning(robot, selection, smart_maps=maps)

    async def selection_issues(
        self,
        robot: AccountRobot,
        prepared: PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> tuple[SelectionIssue, ...]:
        """Report stale map data in a prepared selection before publishing.

        Fetch current maps unless supplied. Whole-home selections return an
        empty tuple. A missing map, changed revision, missing room or zone, or
        changed area policy is reported in the result.
        """
        if not robot.robot_id or prepared.robot.robot_id != robot.robot_id:
            raise ValueError("Cleaning selection belongs to another robot")
        if prepared.smart_map is None:
            return ()
        maps = (
            await self.smart_maps(robot) if smart_maps is None else smart_maps
        )
        return prepared.selection_issues(maps)

    async def preview_selection(
        self,
        robot: AccountRobot,
        selection: Cleaning | Favorite | ScheduledCleaning | PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        estimates: Iterable[TimeEstimate] | None = None,
    ) -> CleaningPreview:
        """Estimate any typed cleaning selection without executing it.

        Supports whole-home and ordered mixed-target Cleaning selections,
        single-robot favorites and new scheduled starts. Pass a prepared
        selection to reuse its exact command. Supply cached estimates to
        skip the estimate request.
        """
        prepared = await self.prepare_selection(
            robot, selection, smart_maps=smart_maps
        )
        if prepared.command.tag_ids and not prepared.areas:
            return CleaningPreview(None, command=prepared.command)
        if estimates is None:
            estimates = await self.time_estimates(robot)
        return cleaning_preview(
            prepared.command,
            robot.robot_id,
            prepared.areas,
            estimates,
        )

    @overload
    async def execute_selection(
        self,
        robot: AccountRobot,
        selection: Cleaning | Favorite | ScheduledCleaning | PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def execute_selection(
        self,
        robot: AccountRobot,
        selection: Cleaning | Favorite | PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float | None,
    ) -> CurrentState | None: ...

    async def execute_selection(
        self,
        robot: AccountRobot,
        selection: Cleaning | Favorite | ScheduledCleaning | PreparedCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Execute or schedule one typed cleaning selection.

        Cleaning and Favorite selections start immediately from their prepared
        command. ScheduledCleaning adds one scheduled start, preserving the
        rest of the schedule. Pass the prepared selection to reuse the
        previewed command. Stale map revisions, missing areas and changed
        policies are rejected before publication. Scheduled selections
        return None and do not accept wait. For immediate starts, wait
        is the confirmation timeout in seconds.
        """
        prepared = await self.prepare_selection(
            robot, selection, smart_maps=smart_maps
        )
        fresh_selection = isinstance(selection, Favorite) or (
            isinstance(selection, ScheduledCleaning)
            and selection.source_favorite is not None
        )
        if not fresh_selection and prepared.smart_map is not None:
            issues = await self.selection_issues(
                robot, prepared, smart_maps=smart_maps
            )
            if issues:
                raise StaleSelectionError(issues)
        if prepared.schedule is not None:
            if wait is not None:
                raise ValueError("Scheduled selections do not start a mission")
            shadows, robot = await self._shadows(robot)
            if prepared.robot is not robot:
                prepared = replace(prepared, robot=robot)
            await shadows.add_prepared_cleaning(prepared)
            return None
        if wait is None:
            controls, _ = await self._controls(robot)
            await controls.start_prepared(prepared)
            return None
        return await self._confirm_state(
            robot,
            wait,
            lambda controls, _target, _state: controls.start_prepared(
                prepared
            ),
            _RUNNING_CHANGE,
        )

    async def preview_cleaning(
        self,
        robot: AccountRobot,
        areas: Sequence[Room | Zone] | None = None,
        *,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
        estimates: Iterable[TimeEstimate] | None = None,
    ) -> CleaningPreview:
        """Estimate a cleaning without starting it or connecting to MQTT.

        Omit areas for the whole home. Classic matches area estimates by
        each target's own preferences. Pass cached estimates to skip the GET.
        Room-only selections without preferences use the legacy room command;
        pass a Cleaning to preview_selection for the shared typed path.
        """
        if areas is None:
            if ordered:
                raise ValueError(
                    "Ordering requires an explicit area selection"
                )
            prepared = prepare_cleaning(
                Cleaning.for_home(robot, preferences=preferences)
            )
            selection: tuple[Room | Zone, ...] = ()
        else:
            selection = tuple(areas)
            floor, targets = selected_areas(selection)
            if preferences is None and all(
                isinstance(area, Room) and area.preferences is None
                for area in selection
            ):
                prepared = prepare_room_cleaning(
                    robot,
                    floor,
                    tuple(
                        area for area in selection if isinstance(area, Room)
                    ),
                    ordered=ordered,
                )
            else:
                prepared = prepare_cleaning(
                    Cleaning(
                        robot=robot,
                        smart_map=floor,
                        targets=targets,
                        ordered=ordered,
                        preferences=preferences,
                    )
                )
        if estimates is None:
            estimates = await self.time_estimates(robot)
        return cleaning_preview(
            prepared.command, robot.robot_id, selection, estimates
        )

    @overload
    async def clean_rooms(
        self,
        robot: AccountRobot,
        rooms: Sequence[Room],
        *,
        ordered: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def clean_rooms(
        self,
        robot: AccountRobot,
        rooms: Sequence[Room],
        *,
        ordered: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float,
    ) -> CurrentState | None: ...

    async def clean_rooms(
        self,
        robot: AccountRobot,
        rooms: Sequence[Room],
        *,
        ordered: bool = False,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Clean rooms on one map. Per-room options require a user revision."""
        floor, targets = selected_areas(rooms)
        if any(t.kind is not AreaType.ROOM for t in targets):
            raise TypeError("Expected rooms only")
        if any(t.preferences is not None for t in targets):
            prepared = prepare_cleaning(
                Cleaning(
                    robot=robot,
                    smart_map=floor,
                    targets=targets,
                    ordered=ordered,
                )
            )
        else:
            prepared = prepare_room_cleaning(
                robot, floor, rooms, ordered=ordered
            )
        return await self.execute_selection(
            robot, prepared, smart_maps=smart_maps, wait=wait
        )

    @overload
    async def clean_areas(
        self,
        robot: AccountRobot,
        areas: Sequence[Room | Zone],
        *,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def clean_areas(
        self,
        robot: AccountRobot,
        areas: Sequence[Room | Zone],
        *,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float,
    ) -> CurrentState | None: ...

    async def clean_areas(
        self,
        robot: AccountRobot,
        areas: Sequence[Room | Zone],
        *,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
        smart_maps: Iterable[SmartMap] | None = None,
        wait: float | None = None,
    ) -> CurrentState | None:
        """Clean rooms and zones with optional per-area preferences."""
        floor, targets = selected_areas(areas)
        return await self.execute_selection(
            robot,
            Cleaning(
                robot=robot,
                smart_map=floor,
                targets=targets,
                ordered=ordered,
                preferences=preferences,
            ),
            smart_maps=smart_maps,
            wait=wait,
        )

    async def _schedule_maps(
        self,
        robot: AccountRobot,
        entries: tuple[ScheduledCleaning, ...],
        smart_maps: Iterable[SmartMap] | None,
    ) -> tuple[SmartMap, ...]:
        favorites = tuple(
            saved
            for entry in entries
            if (saved := entry.source_favorite) is not None
        )
        if not favorites:
            return ()
        maps = await self._favorite_maps(favorites, (robot,), smart_maps)
        return tuple(maps)

    async def add_scheduled_cleaning(
        self,
        robot: AccountRobot,
        entry: ScheduledCleaning,
        *,
        smart_maps: Iterable[SmartMap] | None = None,
    ) -> None:
        """Add one cleaning, preserving the rest of the robot's schedule.

        Reject occupied days on daily schedules and conflicting starts on
        multi-entry schedules. A version conflict raises ShadowRejected.
        Read the schedule again to verify application before retrying.
        """
        maps = await self._schedule_maps(robot, (entry,), smart_maps)
        shadows, robot = await self._shadows(robot)
        await shadows.add_scheduled_cleaning(robot, entry, smart_maps=maps)

    async def edit_scheduled_cleaning(
        self,
        robot: AccountRobot,
        entry: ScheduleEntry,
        *,
        days: Iterable[Day] | None = None,
        local_time: time | None = None,
        repeats_weekly: bool | None = None,
        enabled: bool | None = None,
    ) -> None:
        """Change one start without rebuilding its cleaning command.

        Daily schedules have fixed weekdays. Multi-entry schedules can
        change days and recurrence. A changed or ambiguous entry is rejected.
        """
        updated = replace(
            entry,
            days=entry.days if days is None else frozenset(days),
            local_time=entry.local_time if local_time is None else local_time,
            repeats_weekly=entry.repeats_weekly
            if repeats_weekly is None
            else repeats_weekly,
            enabled=entry.enabled if enabled is None else enabled,
        )
        validate_schedule_time(updated.days, updated.local_time)
        shadows, robot = await self._shadows(robot)
        await shadows.change_scheduled_cleaning(robot, entry, updated)

    async def remove_scheduled_cleaning(
        self, robot: AccountRobot, entry: ScheduleEntry
    ) -> None:
        """Remove one start. Daily schedules keep the disabled slot's time."""
        shadows, robot = await self._shadows(robot)
        await shadows.change_scheduled_cleaning(robot, entry, None)

    async def set_scheduled_cleaning_enabled(
        self,
        robot: AccountRobot,
        entry: ScheduleEntry,
        *,
        enabled: bool,
    ) -> None:
        """Switch one reported cleaning without changing the global hold.

        Pass an entry from schedule(). Changed or ambiguous entries and
        conflicting starts are rejected. Daily schedules resume with start.
        """
        shadows, robot = await self._shadows(robot)
        await shadows.set_scheduled_cleaning_enabled(
            robot, entry, enabled=enabled
        )

    async def replace_schedule(
        self,
        robot: AccountRobot,
        entries: list[ScheduledCleaning] | tuple[ScheduledCleaning, ...],
        *,
        smart_maps: Iterable[SmartMap] | None = None,
        based_on: RobotSchedule | None = None,
    ) -> None:
        """Replace the entire schedule. An empty list clears it.

        Pass the schedule you edited to protect changes since that read.
        Otherwise fetch a fresh version before replacing. A version conflict
        raises ShadowRejected without retrying.
        """
        entries = tuple(entries)
        maps = await self._schedule_maps(robot, entries, smart_maps)
        shadows, robot = await self._shadows(robot)
        change = schedule_update(robot, entries, smart_maps=maps)
        if based_on is None:
            based_on = await shadows.schedule(robot)
        await shadows.write_schedule(
            robot, change, based_on.version_for_update(robot)
        )

    @overload
    async def set_preferences(
        self,
        robot: AccountRobot,
        *,
        wait: None = None,
        **preferences: Unpack[RobotPreferences],
    ) -> None: ...

    @overload
    async def set_preferences(
        self,
        robot: AccountRobot,
        *,
        wait: float,
        **preferences: Unpack[RobotPreferences],
    ) -> RobotSettings | None: ...

    async def set_preferences(
        self,
        robot: AccountRobot,
        *,
        wait: float | None = None,
        **preferences: Unpack[RobotPreferences],
    ) -> RobotSettings | None:
        """Send persistent settings together. Return None by default.

        With wait in seconds, return fresh settings matching the request.
        Return None if already matched, timed out or disconnected at shutdown.
        """
        return await self._write_settings(
            robot, wait, partial(ControlClient.update_settings, **preferences)
        )

    @overload
    async def set_name(
        self, robot: AccountRobot, name: str, *, wait: None = None
    ) -> None: ...

    @overload
    async def set_name(
        self, robot: AccountRobot, name: str, *, wait: float
    ) -> RobotSettings | None: ...

    async def set_name(
        self, robot: AccountRobot, name: str, *, wait: float | None = None
    ) -> RobotSettings | None:
        """Request a name of up to 16 UTF-8 bytes and await broker receipt.

        Read settings or watch_settings to confirm the reported name.
        AccountRobot.name remains the value from the login snapshot.
        """
        return await self._write_settings(
            robot, wait, partial(ControlClient.set_name, name=name)
        )

    @overload
    async def set_voice(
        self,
        robot: AccountRobot,
        voice: RobotVoice,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_voice(
        self,
        robot: AccountRobot,
        voice: RobotVoice,
        *,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_voice(
        self,
        robot: AccountRobot,
        voice: RobotVoice,
        *,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Select an installed voice. Check settings or watch_settings for confirmation."""
        return await self._write_from_settings(
            robot, wait, partial(ControlClient.set_voice, voice=voice)
        )

    @overload
    async def set_child_lock(
        self,
        robot: AccountRobot,
        *,
        enabled: bool,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_child_lock(
        self,
        robot: AccountRobot,
        *,
        enabled: bool,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_child_lock(
        self,
        robot: AccountRobot,
        *,
        enabled: bool,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Enable or disable the robot's physical button lock."""
        return await self._write_from_settings(
            robot, wait, partial(ControlClient.set_child_lock, enabled=enabled)
        )

    @overload
    async def set_readiness_precheck(
        self,
        robot: AccountRobot,
        *,
        enabled: bool | None = None,
        lead_time: timedelta | None = None,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_readiness_precheck(
        self,
        robot: AccountRobot,
        *,
        enabled: bool | None = None,
        lead_time: timedelta | None = None,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_readiness_precheck(
        self,
        robot: AccountRobot,
        *,
        enabled: bool | None = None,
        lead_time: timedelta | None = None,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Request a readiness check before scheduled cleaning.

        Set either field or both. Lead time uses whole seconds. Only fields
        reported by this robot can be changed. Verify via watch_settings.
        """
        return await self._write_from_settings(
            robot,
            wait,
            partial(
                ControlClient.set_readiness_precheck,
                enabled=enabled,
                lead_time=lead_time,
            ),
        )

    @overload
    async def set_schedule_hold(
        self,
        robot: AccountRobot,
        *,
        on_hold: bool,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_schedule_hold(
        self,
        robot: AccountRobot,
        *,
        on_hold: bool,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_schedule_hold(
        self,
        robot: AccountRobot,
        *,
        on_hold: bool,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Suspend or restore scheduled starts without editing their entries."""
        return await self._write_from_settings(
            robot,
            wait,
            partial(ControlClient.set_schedule_hold, on_hold=on_hold),
        )

    @overload
    async def set_bin_detection(
        self,
        robot: AccountRobot,
        detection: BinDetection,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_bin_detection(
        self,
        robot: AccountRobot,
        detection: BinDetection,
        *,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_bin_detection(
        self,
        robot: AccountRobot,
        detection: BinDetection,
        *,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Request the selected combo bin configuration."""
        return await self._write_from_settings(
            robot,
            wait,
            partial(ControlClient.set_bin_detection, detection=detection),
        )

    @overload
    async def set_light(
        self,
        robot: AccountRobot,
        option: ChargingLightPattern,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_light(
        self,
        robot: AccountRobot,
        option: ChargingLightPattern,
        *,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_light(
        self,
        robot: AccountRobot,
        option: ChargingLightPattern,
        *,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Select the charging light pattern."""
        return await self._write_from_settings(
            robot, wait, partial(ControlClient.set_light, option=option)
        )

    @overload
    async def set_pad_wetness(
        self,
        robot: AccountRobot,
        level: PadWetness,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_pad_wetness(
        self,
        robot: AccountRobot,
        level: PadWetness,
        *,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_pad_wetness(
        self,
        robot: AccountRobot,
        level: PadWetness,
        *,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Set wetness for the pad types in this robot's settings."""
        return await self._write_from_settings(
            robot, wait, partial(ControlClient.set_pad_wetness, level=level)
        )

    @overload
    async def set_pass_overlap(
        self,
        robot: AccountRobot,
        overlap: PassOverlap,
        *,
        wait: None = None,
    ) -> None: ...

    @overload
    async def set_pass_overlap(
        self,
        robot: AccountRobot,
        overlap: PassOverlap,
        *,
        wait: float,
    ) -> RobotSettings | None: ...

    async def set_pass_overlap(
        self,
        robot: AccountRobot,
        overlap: PassOverlap,
        *,
        wait: float | None = None,
    ) -> RobotSettings | None:
        """Set the robot's cleaning pass overlap preset."""
        return await self._write_settings(
            robot,
            wait,
            partial(ControlClient.set_pass_overlap, overlap=overlap),
        )
