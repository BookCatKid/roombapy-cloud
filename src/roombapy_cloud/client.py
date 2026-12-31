"""Access Classic cloud shadows on a caller-owned AWS IoT connection."""

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import ExitStack, aclosing
from dataclasses import replace
from functools import partial
from typing import Literal, Protocol, TypedDict, cast
from uuid import uuid4

import awscrt.mqtt_request_response as mqtt
from awscrt.exceptions import AwsCrtError

from ._aws import (
    ShadowTransport,
    StreamEvent,
    await_crt,
    listen,
    require_payload,
)
from ._topics import shadow_topic, validate_prefix
from .account import AccountRobot
from .commands import MissionCommand, PreparedCleaning
from .exceptions import RoombaCloudConnectionError, RoombaCloudServiceError
from .favorites import Favorite
from .maps import SmartMap
from .schedules import (
    ScheduledCleaning,
    ScheduleEntry,
    ScheduleFields,
    append_cleaning,
    edit_entry,
    prepare_scheduled_cleaning,
    unlink_schedule,
)
from .shadows import (
    CurrentState,
    RobotConnectivity,
    RobotHardware,
    RobotIdentity,
    RobotLifetime,
    RobotSchedule,
    RobotServices,
    RobotSettings,
    RobotSoftware,
    ShadowSnapshot,
    ShadowUpdate,
    StateSource,
    UnnamedShadow,
    apply_shadow_update,
    parse_connectivity,
    parse_current_state,
    parse_hardware,
    parse_identity,
    parse_robot_lifetime,
    parse_schedule,
    parse_services,
    parse_settings,
    parse_software,
    parse_unnamed_shadow,
    reported_command,
    reported_schedule_hold,
    schedule_change_pending,
    software_report,
)
from .teaming import TeamingConfiguration, TeamingType


class _Rejection(TypedDict):
    code: int


class ShadowRejected(RoombaCloudServiceError):
    """AWS IoT rejected a shadow request with the given service code."""

    def __init__(self, code: int) -> None:
        self.code: int = code
        super().__init__(f"Shadow request rejected with code {code}")


def _shadow_route(
    robot: str | AccountRobot, name: str | None
) -> tuple[str, str | None]:
    if isinstance(robot, AccountRobot):
        return robot.robot_id, name if robot.supports_named_shadows else None
    return robot, name


class _ShadowReader[T](Protocol):
    def __call__(self, snapshot: ShadowSnapshot, *, robot_id: str) -> T: ...


class ShadowClient:
    """Access shadows using an existing AWS CRT MQTT request-response client.

    The AWS thing name is the Classic robot ID. Supply the IoT topic prefix
    from service discovery when the broker uses a custom namespace.
    The caller owns the connection and its request timeout. Cancellation stops
    waiting for a reply, while the SDK finishes the outstanding request.

    Watchers require CRT streaming subscriptions. Use contextlib.aclosing
    when stopping early. Each yields an initial snapshot and subsequent
    reports, including unrelated changes on a shared shadow. Version gaps
    and resubscriptions trigger a fresh GET.
    """

    def __init__(
        self,
        client: ShadowTransport,
        *,
        iot_topic_prefix: str = "$aws",
        lost: asyncio.Future[None] | None = None,
    ) -> None:
        validate_prefix(iot_topic_prefix)
        self._client: ShadowTransport = client
        self._lost: asyncio.Future[None] | None = lost
        self._iot_topic_prefix: str = iot_topic_prefix

    async def unnamed_shadow(
        self, thing_name: str, *, smart_maps: Iterable[SmartMap] = ()
    ) -> UnnamedShadow:
        """Fetch state, preferences and device information in one unnamed GET."""
        return parse_unnamed_shadow(
            await self._get(thing_name, None),
            robot_id=thing_name,
            smart_maps=smart_maps,
        )

    async def identity(self, thing_name: str) -> RobotIdentity:
        """Read the SKU and Classic category from the unnamed shadow."""
        return parse_identity(
            await self._get(thing_name, None), robot_id=thing_name
        )

    async def services(self, robot: AccountRobot) -> RobotServices:
        thing_name, name = _shadow_route(robot, "ro-services")
        return parse_services(
            await self._get(thing_name, name), robot_id=thing_name
        )

    async def hardware(self, thing_name: str | AccountRobot) -> RobotHardware:
        """Use the robot's shadow layout, or read ro-configinfo by thing name."""
        thing_name, name = _shadow_route(thing_name, "ro-configinfo")
        return parse_hardware(
            await self._get(thing_name, name), robot_id=thing_name
        )

    async def connectivity(
        self, thing_name: str | AccountRobot
    ) -> RobotConnectivity:
        """Use the robot's shadow layout, or read rw-constatus by thing name."""
        thing_name, name = _shadow_route(thing_name, "rw-constatus")
        return parse_connectivity(
            await self._get(thing_name, name), robot_id=thing_name
        )

    async def software(self, thing_name: str | AccountRobot) -> RobotSoftware:
        """Use the robot's shadow layout, or read rw-software by thing name."""
        thing_name, name = _shadow_route(thing_name, "rw-software")
        return parse_software(
            await self._get(thing_name, name), robot_id=thing_name
        )

    async def last_command(self, robot: AccountRobot) -> MissionCommand | None:
        """Read the last reported request, which does not prove execution."""
        robot_id, name = _shadow_route(robot, "rw-software")
        snapshot = await self._get(robot_id, name)
        return reported_command(
            snapshot["state"]["reported"].get("lastCommand")
        )

    async def current_state(
        self, thing_name: str | AccountRobot
    ) -> CurrentState:
        """Use the robot's shadow layout, or read ro-currentstate by thing name."""
        sku = thing_name.sku if isinstance(thing_name, AccountRobot) else None
        thing_name, name = _shadow_route(thing_name, "ro-currentstate")
        return parse_current_state(
            await self._get(thing_name, name), robot_id=thing_name, sku=sku
        )

    async def state_and_settings(
        self, robot: AccountRobot
    ) -> tuple[CurrentState, RobotSettings]:
        """Read both reports from one snapshot on shared-shadow robots."""
        if robot.supports_named_shadows:
            return await self.current_state(robot), await self.settings(robot)
        snapshot = await self._get(robot.robot_id, None)
        return (
            parse_current_state(
                snapshot, robot_id=robot.robot_id, sku=robot.sku
            ),
            parse_settings(snapshot, robot_id=robot.robot_id),
        )

    async def lifetime(self, thing_name: str | AccountRobot) -> RobotLifetime:
        """Read robot totals in one shared GET or two separate named GETs.

        A bare thing name selects the named layout. The two reads are not atomic.
        """
        robot_id, name = _shadow_route(thing_name, "ro-currentstate")
        snapshot = await self._get(robot_id, name)
        statistics = (
            await self._get(robot_id, "ro-stats") if name is not None else None
        )
        return parse_robot_lifetime(
            snapshot, statistics=statistics, robot_id=robot_id
        )

    async def schedule(
        self,
        thing_name: str | AccountRobot,
        *,
        include_hold: bool = False,
        smart_maps: Iterable[SmartMap] = (),
    ) -> RobotSchedule:
        """Read a schedule and optionally its separate settings report."""
        robot_id, name = _shadow_route(thing_name, "rw-schedule")
        schedule = parse_schedule(
            await self._get(robot_id, name),
            robot_id=robot_id,
            smart_maps=smart_maps,
        )
        if include_hold and name is not None:
            settings = await self._get(robot_id, "rw-settings")
            schedule = replace(
                schedule, on_hold=reported_schedule_hold(settings)
            )
        return schedule

    async def active_schedule(
        self,
        robot: AccountRobot,
        *,
        smart_maps: Iterable[SmartMap] = (),
        require_clock: bool = False,
    ) -> tuple[tuple[ScheduleEntry, ...] | None, CurrentState | None]:
        """Read active entries and the clock once per required shadow."""
        if robot.supports_named_shadows:
            schedule = await self.schedule(robot, smart_maps=smart_maps)
            if schedule.entries is None or any(
                entry.enabled for entry in schedule.entries
            ):
                active = schedule.active_entries(await self.settings(robot))
            else:
                active = ()
            state = (
                await self.current_state(robot)
                if active or require_clock
                else None
            )
            return active, state
        snapshot = await self._get(robot.robot_id, None)
        schedule = parse_schedule(
            snapshot, robot_id=robot.robot_id, smart_maps=smart_maps
        )
        active = schedule.active_entries()
        state = (
            parse_current_state(
                snapshot, robot_id=robot.robot_id, sku=robot.sku
            )
            if active or require_clock
            else None
        )
        return active, state

    async def add_scheduled_cleaning(
        self,
        robot: AccountRobot,
        entry: ScheduledCleaning,
        *,
        smart_maps: tuple[SmartMap, ...] = (),
    ) -> None:
        """Append once against the reported schedule version."""
        prepared = prepare_scheduled_cleaning(
            robot, entry, smart_maps=smart_maps
        )
        await self.add_prepared_cleaning(prepared)

    async def add_prepared_cleaning(self, prepared: PreparedCleaning) -> None:
        """Append a resolved schedule against the latest shadow version."""
        robot = prepared.robot
        snapshot = await self.schedule_snapshot(robot, allow_daily=True)
        change = append_cleaning(prepared, snapshot["state"]["reported"])
        await self.write_schedule(robot, change, shadow_version(snapshot))

    async def set_scheduled_cleaning_enabled(
        self, robot: AccountRobot, entry: ScheduleEntry, *, enabled: bool
    ) -> None:
        await self.change_scheduled_cleaning(
            robot, entry, replace(entry, enabled=enabled)
        )

    async def change_scheduled_cleaning(
        self,
        robot: AccountRobot,
        entry: ScheduleEntry,
        updated: ScheduleEntry | None,
    ) -> None:
        if entry.robot_id != robot.robot_id:
            raise ValueError("Scheduled cleaning belongs to another robot")
        snapshot = await self.schedule_snapshot(robot, allow_daily=True)
        change = edit_entry(snapshot["state"]["reported"], entry, updated)
        if change is not None:
            await self.write_schedule(robot, change, shadow_version(snapshot))

    async def unlink_schedule_favorite(
        self, robot: AccountRobot, favorite: Favorite
    ) -> int:
        """Detach all matching cleanings without deleting them or the favorite.

        Return the number of links removed in the accepted shadow update.
        Acceptance does not confirm robot application. Refresh after cancellation,
        a timeout or a version conflict before attempting another change.
        """
        return await self._unlink_schedule(
            robot, "favorite", favorite.favorite_id
        )

    async def unlink_schedule_team(
        self, robot: AccountRobot, action: TeamingConfiguration
    ) -> int:
        """Keep primary cleanings and remove their link to this scheduled team.

        Return the number of links in the accepted update. The secondary
        configuration remains in the cloud until removed separately.
        """
        if action.primary_robot_id != robot.robot_id:
            raise ValueError("Expected the primary robot")
        if action.kind is not TeamingType.SCHEDULED or not action.team_id:
            raise ValueError("Expected a scheduled teaming action")
        return await self._unlink_schedule(robot, "team", action.team_id)

    async def _unlink_schedule(
        self, robot: AccountRobot, kind: Literal["favorite", "team"], key: str
    ) -> int:
        snapshot = await self.schedule_snapshot(robot)
        change, count = unlink_schedule(
            snapshot["state"]["reported"], kind, key
        )
        if count:
            await self.write_schedule(robot, change, shadow_version(snapshot))
        return count

    async def write_schedule(
        self, robot: AccountRobot, change: ScheduleFields, version: int
    ) -> None:
        thing_name, name = _shadow_route(robot, "rw-schedule")
        _ = await self._request(
            thing_name,
            name,
            {"version": version, "state": {"desired": change}},
        )

    async def schedule_snapshot(
        self, robot: AccountRobot, *, allow_daily: bool = False
    ) -> ShadowSnapshot:
        multiple = robot.capabilities.supports_multiple_schedules
        if multiple is None:
            raise ValueError("Unknown robot schedule format")
        daily = not multiple
        if daily and not allow_daily:
            raise ValueError("Schedule links require a multi-entry schedule")
        thing_name, name = _shadow_route(robot, "rw-schedule")
        snapshot = await self._get(thing_name, name)
        reported = snapshot["state"]["reported"]
        key: Literal["cleanSchedule", "cleanSchedule2"] = (
            "cleanSchedule" if daily else "cleanSchedule2"
        )
        other = "cleanSchedule2" if daily else "cleanSchedule"
        if schedule_change_pending(snapshot):
            raise ValueError("Schedule change pending")
        if key not in reported or other in reported:
            raise ValueError("Expected the robot's reported schedule format")
        return snapshot

    async def settings(self, thing_name: str | AccountRobot) -> RobotSettings:
        """Use the robot's shadow layout, or read rw-settings by thing name."""
        thing_name, name = _shadow_route(thing_name, "rw-settings")
        return parse_settings(
            await self._get(thing_name, name), robot_id=thing_name
        )

    async def watch_current_state(
        self,
        robot: AccountRobot,
        *,
        resuming: bool = False,
    ) -> AsyncGenerator[CurrentState]:
        """Watch reported state with snapshot and recovery provenance."""
        robot_id, name = _shadow_route(robot, "ro-currentstate")
        async with aclosing(self._reports(robot_id, (name,))) as reports:
            async for snapshots, source in reports:
                if resuming and source is StateSource.SNAPSHOT:
                    source = StateSource.RESUBSCRIBED
                yield parse_current_state(
                    snapshots[name],
                    robot_id=robot_id,
                    sku=robot.sku,
                    source=source,
                )

    def watch_connectivity(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotConnectivity]:
        """Watch robot connectivity reports independently of the MQTT session."""
        return self._watch(robot, "rw-constatus", parse_connectivity)

    def watch_services(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotServices]:
        return self._watch(robot, "ro-services", parse_services)

    def watch_identity(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotIdentity]:
        return self._watch(robot, None, parse_identity)

    def watch_hardware(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotHardware]:
        """Watch reported battery type and hardware revisions."""
        return self._watch(robot, "ro-configinfo", parse_hardware)

    async def watch_software(
        self,
        robot: AccountRobot,
        *,
        smart_maps: tuple[SmartMap, ...] = (),
        load_maps: Callable[[], Awaitable[Iterable[SmartMap]]] | None = None,
    ) -> AsyncGenerator[RobotSoftware]:
        """Reuse the reported command across unrelated shadow patches."""
        robot_id, name = _shadow_route(robot, "rw-software")
        previous = None
        command = None
        async with aclosing(self._reports(robot_id, (name,))) as reports:
            async for snapshots, _ in reports:
                snapshot = snapshots[name]
                raw = snapshot["state"]["reported"].get("lastCommand")
                if raw is not previous:
                    previous = raw
                    command = reported_command(
                        raw, robot_id=robot_id, smart_maps=smart_maps
                    )
                    if (
                        load_maps is not None
                        and command is not None
                        and command.needs_area_names(robot_id)
                    ):
                        smart_maps = tuple(await load_maps())
                        load_maps = None
                        command = command.with_area_names(
                            smart_maps, robot_id=robot_id
                        )
                yield software_report(snapshot, robot_id, command)

    def watch_settings(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotSettings]:
        """Watch reported settings, excluding pending desired changes."""
        return self._watch(robot, "rw-settings", parse_settings)

    async def watch_schedule(
        self,
        robot: AccountRobot,
        *,
        include_hold: bool = False,
        smart_maps: Iterable[SmartMap] = (),
        load_maps: Callable[[], Awaitable[Iterable[SmartMap]]] | None = None,
    ) -> AsyncGenerator[RobotSchedule]:
        """Watch the schedule and optionally changes to the reported hold."""
        robot_id, name = _shadow_route(robot, "rw-schedule")
        names = (
            (name, "rw-settings")
            if include_hold and name is not None
            else (name,)
        )
        maps = tuple(smart_maps)
        previous = None
        schedule = None
        stream = self._reports(robot_id, names, watch_schedule=True)
        async with aclosing(stream) as reports:
            async for snapshots, _ in reports:
                snapshot = snapshots[name]
                if schedule is None or snapshot is not previous:
                    schedule = parse_schedule(
                        snapshot, robot_id=robot_id, smart_maps=maps
                    )
                    if load_maps is not None and schedule.needs_area_names:
                        maps = tuple(await load_maps())
                        load_maps = None
                        schedule = schedule.with_area_names(maps)
                if "rw-settings" in snapshots:
                    hold = reported_schedule_hold(snapshots["rw-settings"])
                    if snapshot is previous and hold is schedule.on_hold:
                        continue
                    schedule = replace(schedule, on_hold=hold)
                previous = snapshot
                yield schedule

    async def watch_lifetime(
        self, robot: AccountRobot
    ) -> AsyncGenerator[RobotLifetime]:
        """Wait for both initial reports on robots with separate statistics."""
        names = (
            ("ro-currentstate", "ro-stats")
            if robot.supports_named_shadows
            else (None,)
        )
        async with aclosing(self._reports(robot.robot_id, names)) as reports:
            async for snapshots, _ in reports:
                yield parse_robot_lifetime(
                    snapshots[names[0]],
                    statistics=snapshots.get("ro-stats"),
                    robot_id=robot.robot_id,
                )

    async def _watch[T](
        self, robot: AccountRobot, shadow: str | None, read: _ShadowReader[T]
    ) -> AsyncGenerator[T]:
        robot_id, name = _shadow_route(robot, shadow)
        stream = self._reports(robot_id, (name,))
        async with aclosing(stream) as reports:
            async for snapshots, _ in reports:
                yield read(snapshots[name], robot_id=robot_id)

    async def _reports(
        self,
        robot_id: str,
        names: tuple[str | None, ...],
        *,
        watch_schedule: bool = False,
    ) -> AsyncGenerator[tuple[dict[str | None, ShadowSnapshot], StateSource]]:
        events: asyncio.Queue[tuple[str | None, StreamEvent]] = asyncio.Queue()

        def enqueue(name: str | None, event: StreamEvent) -> None:
            events.put_nowait((name, event))

        topics = {
            name: shadow_topic(self._iot_topic_prefix, robot_id, name)
            + "/update/accepted"
            for name in names
        }
        status = mqtt.SubscriptionStatusEventType
        snapshots: dict[str | None, ShadowSnapshot] = {}
        versions: dict[str | None, int] = {}
        changed = False
        with ExitStack() as stack:
            for name, topic in topics.items():
                stack.enter_context(
                    listen(
                        self._client, topic, partial(enqueue, name), self._lost
                    )
                )
            while True:
                name, event = await events.get()
                version = versions.get(name)
                if isinstance(event, mqtt.SubscriptionStatusEvent):
                    if event.type == status.SUBSCRIPTION_HALTED:
                        raise RoombaCloudConnectionError(
                            "Shadow subscription halted"
                        ) from event.error
                    if event.type == status.SUBSCRIPTION_LOST:
                        snapshots.pop(name, None)
                        continue
                    minimum = version
                    source = (
                        StateSource.SNAPSHOT
                        if version is None
                        else StateSource.RESUBSCRIBED
                    )
                    refresh = True
                else:
                    if event.topic != topics[name]:
                        raise ValueError("Unexpected shadow update topic")
                    if name not in snapshots or version is None:
                        continue
                    update = cast(
                        "ShadowUpdate",
                        json.loads(require_payload(event.payload)),
                    )
                    incoming = shadow_version(update)
                    if incoming <= version:
                        continue
                    minimum = incoming
                    refresh = incoming > version + 1
                    source = (
                        StateSource.GAP_REFRESH
                        if refresh
                        else StateSource.PATCH
                    )
                    if not refresh:
                        versions[name] = incoming
                        merged = apply_shadow_update(
                            snapshots[name],
                            update,
                            watch_schedule=watch_schedule,
                        )
                        if merged is None:
                            continue
                        snapshots[name] = merged
                        changed = True

                if refresh:
                    fresh = await self._get(robot_id, name)
                    latest = shadow_version(fresh)
                    if minimum is not None and latest < minimum:
                        raise ValueError(
                            "Shadow refresh returned an older version"
                        )
                    snapshots[name] = fresh
                    versions[name] = latest
                    changed |= latest != version
                if changed and len(snapshots) == len(names):
                    changed = False
                    yield snapshots.copy(), source

    async def _get(self, thing_name: str, name: str | None) -> ShadowSnapshot:
        return cast(
            "ShadowSnapshot", json.loads(await self._request(thing_name, name))
        )

    async def _request(
        self,
        thing_name: str,
        name: str | None,
        update: dict[str, object] | None = None,
    ) -> bytes:
        operation = "/get" if update is None else "/update"
        topic = (
            shadow_topic(self._iot_topic_prefix, thing_name, name) + operation
        )
        accepted = f"{topic}/accepted"
        rejected = f"{topic}/rejected"
        token = uuid4().hex
        options = mqtt.RequestOptions(
            subscription_topic_filters=[accepted, rejected],
            response_paths=[
                mqtt.ResponsePath(accepted, "clientToken"),
                mqtt.ResponsePath(rejected, "clientToken"),
            ],
            publish_topic=topic,
            payload=json.dumps(
                {**(update or {}), "clientToken": token}
            ).encode(),
            correlation_token=token,
        )
        if self._lost is not None and self._lost.done():
            raise RoombaCloudConnectionError("MQTT session ended")
        try:
            response = await await_crt(
                self._client.make_request(options), lost=self._lost
            )
        except (AwsCrtError, OSError) as exc:
            raise RoombaCloudConnectionError("Shadow request failed") from exc
        if response.topic not in (accepted, rejected):
            raise ValueError("Unexpected shadow response topic")
        payload = require_payload(response.payload)
        if response.topic == rejected:
            raise ShadowRejected(
                cast("_Rejection", json.loads(payload))["code"]
            )
        return payload


def shadow_version(snapshot: ShadowSnapshot | ShadowUpdate) -> int:
    version = snapshot.get("version")
    if type(version) is not int:
        raise ValueError("Expected an integer shadow version")
    return version
