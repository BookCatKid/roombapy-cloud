"""Mission controls over a caller-owned Classic cloud MQTT connection."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from secrets import randbelow
from time import time
from typing import Protocol, TypedDict, Unpack, cast

import awscrt.mqtt_request_response as mqtt

from ._aws import StreamTransport, require_payload, subscription
from ._topics import shadow_topic, thing_topic, validate_prefix
from .account import AccountRobot
from .commands import (
    AreaTarget,
    Cleaning,
    CommandPayload,
    PreparedCleaning,
    prepare_cleaning,
    room_command,
    validate_map,
)
from .docks import DockControl
from .exceptions import RoombaCloudConnectionError
from .favorites import Favorite, prepare_favorite
from .lights import ChargingLightPattern, LightOption, LightSetting
from .maps import SmartMap
from .missions import (
    MissionTimeline,
    TimelineReport,
    parse_mission_timeline,
    timeline_has_map_references,
)
from .modes import ObstacleAvoidance
from .pads import PadWetness, PadWetnessFields, PassOverlap
from .preferences import CleaningPasses, CleaningPreferences, VacuumPower
from .profiles import SuctionLevel
from .schedules import ScheduledCleaning, ScheduleFields, schedule_update
from .shadows import (
    BinDetection,
    CurrentState,
    PrecheckFields,
    RobotSettings,
    SettingsFields,
)
from .voices import RobotVoice, VoiceChange


class RobotPreferences(TypedDict, total=False):
    passes: CleaningPasses
    vacuum_power: VacuumPower
    suction_level: SuctionLevel
    edge_cleaning: bool
    careful_drive: bool
    obstacle_avoidance: ObstacleAvoidance
    pause_on_full_bin: bool
    pause_on_dirty_pad: bool
    pad_drying_allowed: bool
    map_upload_allowed: bool
    map_learning_allowed: bool
    continuous_learning_allowed: bool
    wifi_device_localization_allowed: bool
    ble_device_localization_allowed: bool
    tile_scan_allowed: bool


type SettingsMatch = Callable[[RobotSettings], bool]


def _switch(value: bool, available: bool | None, label: str) -> bool:
    if available is not True:
        raise ValueError(f"{label} is unsupported or unknown")
    return value


class Control(Enum):
    """FIND requests a locating sound. SPOT requests a spot clean."""

    FIND = "find"
    SPOT = "spot"
    START = "start"
    PAUSE = "pause"
    RESUME = "resume"
    STOP = "stop"
    DOCK = "dock"


class _Publisher(Protocol):
    async def publish(
        self, topic: str, payload: bytes, /, *, qos: int, retain: bool
    ) -> None: ...


def remote_command(command: CommandPayload) -> CommandPayload:
    return {**command, "time": int(time()), "initiator": "rmtApp"}


@dataclass(slots=True)
class _TimelineRead:
    task: asyncio.Task[TimelineReport]
    readers: int = 0


class ControlClient:
    """Use a connected async MQTT publisher and the discovered robot topic prefix.

    The publisher must await broker acknowledgment and never queue offline
    commands or replay them on reconnect. Discard disconnected sessions.
    """

    def __init__(
        self,
        publisher: _Publisher,
        *,
        robot_topic_prefix: str,
        iot_topic_prefix: str = "$aws",
        lost: asyncio.Future[None] | None = None,
    ) -> None:
        validate_prefix(robot_topic_prefix)
        validate_prefix(iot_topic_prefix)
        self._iot_topic_prefix: str = iot_topic_prefix
        self._publisher: _Publisher = publisher
        self._prefix: str = robot_topic_prefix
        self._lost: asyncio.Future[None] | None = lost
        self._timelines: dict[str, _TimelineRead] = {}

    async def mission_timeline(
        self,
        robot: AccountRobot,
        *,
        reports: StreamTransport,
        timeout: float,
        smart_maps: Iterable[SmartMap] = (),
        load_maps: Callable[[], Awaitable[Iterable[SmartMap]]] | None = None,
    ) -> MissionTimeline:
        """Request one timeline using a caller-owned CRT client for reports.

        Enable streaming subscriptions on reports. The timeout in seconds
        includes subscription, publication and waiting for the matching reply.
        Concurrent readers share the request and keep their own deadlines.
        """
        if robot.capabilities.supports_mission_timeline is not True:
            raise ValueError("Timeline requests are unsupported or unknown")
        base = thing_topic(self._prefix, robot.robot_id) + "/mission/timeline"
        # Classic firmware stores one pending request ID per robot.
        async with asyncio.timeout(timeout):
            pending = self._timelines.get(base)
            if pending is None or pending.task.done():
                pending = _TimelineRead(
                    asyncio.create_task(self._request_timeline(base, reports))
                )
                self._timelines[base] = pending
            pending.readers += 1
            try:
                report = await asyncio.shield(pending.task)
            finally:
                pending.readers -= 1
                if (
                    not pending.readers
                    and self._timelines.get(base) is pending
                ):
                    del self._timelines[base]
                    if pending.task.cancel():
                        _ = await asyncio.gather(
                            pending.task, return_exceptions=True
                        )
        if load_maps is not None and timeline_has_map_references(
            report, robot.robot_id
        ):
            smart_maps = await load_maps()
        return parse_mission_timeline(
            report,
            robot_id=robot.robot_id,
            sku=robot.sku,
            smart_maps=smart_maps,
        )

    async def _request_timeline(
        self, base: str, reports: StreamTransport
    ) -> TimelineReport:
        topic = base + "/report"
        # Lewis treats zero as an unsolicited report and omits the ID.
        request_id = 1 + randbelow(2**31 - 1)
        sent = False
        status = mqtt.SubscriptionStatusEventType
        with subscription(reports, topic, self._lost) as events:
            while True:
                event = await events.get()
                if isinstance(event, mqtt.SubscriptionStatusEvent):
                    if event.type != status.SUBSCRIPTION_ESTABLISHED:
                        raise RoombaCloudConnectionError(
                            "Timeline subscription interrupted"
                        ) from event.error
                    if not sent:
                        payload = json.dumps(
                            {"timelineRequestId": request_id}
                        ).encode()
                        await self._publisher.publish(
                            base + "/request", payload, qos=1, retain=False
                        )
                        sent = True
                elif sent and event.topic == topic:
                    report = cast(
                        "TimelineReport",
                        json.loads(require_payload(event.payload)),
                    )
                    token = report.get("timelineRequestId")
                    if type(token) is int and token == request_id:
                        return report

    async def send(self, robot_id: str, control: Control) -> None:
        """Publish once. Broker acknowledgment does not confirm robot action.

        Failure or cancellation can leave delivery uncertain. Check reported
        state before deciding whether to send another command.
        """
        await self.publish_command(robot_id, {"command": control.value})

    async def start(
        self,
        robot: AccountRobot,
        *,
        preferences: CleaningPreferences | None = None,
    ) -> None:
        """Start whole-home cleaning with mission-specific preferences."""
        await self.start_prepared(
            prepare_cleaning(Cleaning.for_home(robot, preferences=preferences))
        )

    async def start_prepared(self, prepared: PreparedCleaning) -> None:
        """Publish one prepared command without changing its selection."""
        if prepared.schedule is not None:
            raise ValueError("A scheduled cleaning cannot start immediately")
        await self.publish_command(
            prepared.robot.robot_id, prepared.to_payload()
        )

    async def start_favorite(
        self,
        robot: AccountRobot,
        favorite: Favorite,
        *,
        smart_maps: Iterable[SmartMap] = (),
    ) -> None:
        """Request a single saved cleaning. Supply current maps for area targets.

        Smart Clean requires the unmodified recommendation and matching map
        revisions. Broker acknowledgment does not confirm that the robot started.
        """
        await self.start_prepared(
            prepare_favorite(favorite, robot, smart_maps)
        )

    async def replace_schedule(
        self,
        robot: AccountRobot,
        entries: list[ScheduledCleaning] | tuple[ScheduledCleaning, ...],
        *,
        smart_maps: tuple[SmartMap, ...] = (),
    ) -> None:
        """Replace the entire schedule with new whole-home or targeted cleanings.

        An empty list clears all entries, including targeted cleanings.
        Uses the IoT shadow prefix. Broker receipt does not confirm application.
        """
        desired = schedule_update(robot, entries, smart_maps=smart_maps)
        await self._update_shadow(robot, "rw-schedule", desired)

    async def set_name(self, robot: AccountRobot, name: str) -> SettingsMatch:
        """Request the Classic robot name through the settings shadow."""
        if not name.strip(" ") or re.search(r'[/\\"\x00-\x1f\x7f]', name):
            raise ValueError("Blank robot name or invalid characters")
        if len(name.encode("utf-8")) > 16:
            raise ValueError("Robot name exceeds 16 UTF-8 bytes")
        await self._update_shadow(robot, "rw-settings", {"name": name})
        return lambda settings: settings.name == name

    async def set_voice(
        self, robot: AccountRobot, settings: RobotSettings, voice: RobotVoice
    ) -> SettingsMatch:
        """Resolve the chosen voice using the selected robot's installed options."""
        if settings.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        matches = [
            item for item in settings.available_voices or () if item == voice
        ]
        if len(matches) != 1:
            raise ValueError("Expected one matching installed robot voice")
        selected = matches[0]
        await self._update_shadow(
            robot, "rw-settings", selected.selection_payload()
        )
        return lambda snapshot: snapshot.voice == selected

    async def set_light(
        self,
        robot: AccountRobot,
        settings: RobotSettings,
        option: LightOption | ChargingLightPattern,
    ) -> SettingsMatch:
        """Request a charging ring or display option for the reporting robot.

        Choose from robot.charging_light_options or supply a device-specific
        LightOption. Read settings again to confirm the change.
        """
        if isinstance(option, ChargingLightPattern):
            choices = robot.charging_light_options
            if choices is None or option not in choices:
                raise ValueError(
                    "Charging light pattern unavailable in the robot profile"
                )
            option = LightOption(
                LightSetting.CHARGING_RING, option, robot_id=robot.robot_id
            )
        if (
            settings.robot_id != robot.robot_id
            or option.robot_id != robot.robot_id
        ):
            raise ValueError(
                "Settings and light option must belong to the selected robot"
            )
        desired: SettingsFields[bool]
        if option.setting is LightSetting.CHARGING_RING:
            if settings.charging_light_pattern is None:
                raise ValueError(
                    "Robot has not reported a charging light pattern"
                )
            desired = {"chrgLrPtrn": option.code}
            code = option.code

            def matches(snapshot: RobotSettings) -> bool:
                return snapshot.charging_light_pattern == code

        else:
            if settings.display_light is None:
                raise ValueError("Robot has not reported a display light")
            desired = {"dispLight": option.code}
            code = option.code

            def matches(snapshot: RobotSettings) -> bool:
                return snapshot.display_light == code

        await self._update_shadow(robot, "rw-settings", desired)
        return matches

    async def set_bin_detection(
        self,
        robot: AccountRobot,
        settings: RobotSettings,
        detection: BinDetection,
    ) -> SettingsMatch:
        """Request a combo bin configuration. Verify it in a subsequent report."""
        if settings.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        if settings.bin_detection is None:
            raise ValueError("Robot has not reported a bin detection setting")
        await self._update_shadow(
            robot, "rw-settings", {"binTypeDetect": detection.value}
        )
        return lambda snapshot: snapshot.bin_detection == detection

    async def set_child_lock(
        self, robot: AccountRobot, settings: RobotSettings, *, enabled: bool
    ) -> SettingsMatch:
        """Request a child-lock change on a robot that reports the switch.

        Read reported settings again to confirm the change after broker receipt.
        """
        if settings.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        if settings.child_lock is None:
            raise ValueError("Robot has not reported a child lock switch")
        await self._update_shadow(robot, "rw-settings", {"childLock": enabled})
        return lambda snapshot: snapshot.child_lock is enabled

    async def set_readiness_precheck(
        self,
        robot: AccountRobot,
        settings: RobotSettings,
        *,
        enabled: bool | None = None,
        lead_time: timedelta | None = None,
    ) -> SettingsMatch:
        """Change only the requested precheck fields supported by this robot."""
        if settings.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        change: PrecheckFields = {}
        if enabled is not None:
            if settings.readiness_precheck_enabled is None:
                raise ValueError("Robot has not reported a readiness switch")
            change["readiness"] = int(enabled)
        if lead_time is not None:
            if settings.readiness_precheck_lead_time is None:
                raise ValueError(
                    "Robot has not reported a readiness lead time"
                )
            seconds = lead_time // timedelta(seconds=1)
            if lead_time.microseconds or not 0 <= seconds < 2**31:
                raise ValueError(
                    "Expected whole seconds in the nonnegative int32 range"
                )
            change["readinessTm"] = seconds
        if not change:
            raise ValueError("Supply enabled or lead_time")
        await self._update_shadow(robot, "rw-settings", {"precheck": change})

        def matches(snapshot: RobotSettings) -> bool:
            if (
                enabled is not None
                and snapshot.readiness_precheck_enabled is not enabled
            ):
                return False
            return (
                lead_time is None
                or snapshot.readiness_precheck_lead_time == lead_time
            )

        return matches

    async def set_schedule_hold(
        self, robot: AccountRobot, settings: RobotSettings, *, on_hold: bool
    ) -> SettingsMatch:
        """Pause or resume scheduled starts without changing individual entries.

        The hold persists until cleared. Read the reported settings again
        after broker acknowledgment to verify the robot applied the switch.
        """
        if settings.robot_id != robot.robot_id:
            raise ValueError("Settings must belong to the selected robot")
        if settings.schedule_on_hold is None:
            raise ValueError("Robot has not reported a schedule hold switch")
        await self._update_shadow(robot, "rw-settings", {"schedHold": on_hold})
        return lambda snapshot: snapshot.schedule_on_hold is on_hold

    async def set_pass_overlap(
        self, robot: AccountRobot, overlap: PassOverlap
    ) -> SettingsMatch:
        """Request a mop cleaning pattern. Check reported settings after receipt."""
        if robot.capabilities.supports_pass_overlap is not True:
            raise ValueError("Pass overlap is unsupported or unknown")
        await self._update_shadow(
            robot, "rw-settings", {"rankOverlap": overlap.value}
        )
        return lambda snapshot: snapshot.pass_overlap == overlap

    async def set_pad_wetness(
        self, robot: AccountRobot, settings: RobotSettings, level: PadWetness
    ) -> SettingsMatch:
        """Set wetness for the pad types in this robot's reported settings."""
        options = settings.pad_wetness_options(robot)
        if options is None or level not in options:
            raise ValueError("Pad wetness level is unsupported or unknown")
        wetness: PadWetnessFields
        if settings.pad_plate_wetness is not None:
            wetness = {"padPlate": int(level)}

            def matches(snapshot: RobotSettings) -> bool:
                return snapshot.pad_plate_wetness == level

        else:
            wetness = {"reusable": int(level)}
            if settings.disposable_pad_wetness is not None:
                wetness["disposable"] = int(level)

                def matches(snapshot: RobotSettings) -> bool:
                    return (
                        snapshot.reusable_pad_wetness == level
                        and snapshot.disposable_pad_wetness == level
                    )

            else:

                def matches(snapshot: RobotSettings) -> bool:
                    return snapshot.reusable_pad_wetness == level

        await self._update_shadow(
            robot, "rw-settings", {"padWetness": wetness}
        )
        return matches

    async def update_settings(
        self,
        robot: AccountRobot,
        **preferences: Unpack[RobotPreferences],
    ) -> SettingsMatch:
        """Publish only the supplied persistent settings in one desired update.

        Choose suction_level from robot.suction_level_options for discrete
        levels. Use vacuum_power for robots with the carpet boost setting.
        Read ShadowClient.settings(robot) to verify application after broker receipt.

        Map switches change robot settings only. Android's full Smart Map
        privacy-off flow also requests permanent deletion of associated map
        data. This method never sends that separate deletion request.
        """
        if preferences.keys() - RobotPreferences.__optional_keys__:
            raise ValueError("Unknown robot preference")
        cap = robot.capabilities
        desired: SettingsFields[bool] = {}
        checks: list[SettingsMatch] = []
        if "passes" in preferences:
            passes = preferences["passes"]
            options = robot.cleaning_pass_options
            if options is None or passes not in options:
                raise ValueError(
                    "Requested pass setting is unsupported or unknown"
                )
            desired["twoPass"], desired["noAutoPasses"] = passes.value
            checks.append(lambda settings: settings.passes == passes)
        if "suction_level" in preferences:
            suction_level = preferences["suction_level"]
            if "vacuum_power" in preferences:
                raise ValueError("Choose one power setting")
            levels = robot.suction_level_options
            if levels is None or suction_level not in levels:
                raise ValueError("Suction level is unsupported or unknown")
            desired["suctionLevel"] = int(suction_level)
            checks.append(
                lambda settings: settings.suction_level == suction_level
            )
        if "vacuum_power" in preferences:
            vacuum_power = preferences["vacuum_power"]
            if cap.supports_carpet_boost is not True:
                raise ValueError(
                    "Vacuum power setting is unsupported or unknown"
                )
            desired["carpetBoost"], desired["vacHigh"] = vacuum_power.value
            checks.append(
                lambda settings: settings.vacuum_power == vacuum_power
            )
        if "obstacle_avoidance" in preferences:
            avoidance = preferences["obstacle_avoidance"]
            if cap.supports_obstacle_avoidance is not True:
                raise ValueError(
                    "Obstacle avoidance is unsupported or unknown"
                )
            desired["odoaMode"] = int(avoidance)
            checks.append(
                lambda settings: settings.obstacle_avoidance == avoidance
            )
        if "careful_drive" in preferences:
            careful_drive = _switch(
                preferences["careful_drive"],
                cap.supports_careful_drive,
                "Careful drive",
            )
            desired["gentleMode"] = int(careful_drive)
            checks.append(
                lambda settings: settings.careful_drive is careful_drive
            )
        if "edge_cleaning" in preferences:
            edge_cleaning = _switch(
                preferences["edge_cleaning"],
                cap.supports_edge_cleaning,
                "Edge cleaning",
            )
            desired["openOnly"] = not edge_cleaning
            checks.append(
                lambda settings: settings.edge_cleaning is edge_cleaning
            )
        if "pause_on_full_bin" in preferences:
            pause_on_full_bin = _switch(
                preferences["pause_on_full_bin"],
                cap.supports_bin_pause,
                "Full bin pause",
            )
            desired["binPause"] = pause_on_full_bin
            checks.append(
                lambda settings: (
                    settings.pause_on_full_bin is pause_on_full_bin
                )
            )
        if "pause_on_dirty_pad" in preferences:
            pause_on_dirty_pad = _switch(
                preferences["pause_on_dirty_pad"],
                cap.supports_dirty_pad_pause,
                "Dirty pad pause",
            )
            desired["padDirtyPause"] = int(pause_on_dirty_pad)
            checks.append(
                lambda settings: (
                    settings.pause_on_dirty_pad is pause_on_dirty_pad
                )
            )
        if "pad_drying_allowed" in preferences:
            pad_drying_allowed = _switch(
                preferences["pad_drying_allowed"],
                cap.supports_pad_drying,
                "Pad drying",
            )
            desired["padDryAllowed"] = int(pad_drying_allowed)
            checks.append(
                lambda settings: (
                    settings.pad_drying_allowed is pad_drying_allowed
                )
            )
        if "map_upload_allowed" in preferences:
            map_upload_allowed = _switch(
                preferences["map_upload_allowed"],
                cap.supports_map_upload,
                "Map upload",
            )
            desired["mapUploadAllowed"] = map_upload_allowed
            checks.append(
                lambda settings: (
                    settings.map_upload_allowed is map_upload_allowed
                )
            )
        if "map_learning_allowed" in preferences:
            map_learning_allowed = _switch(
                preferences["map_learning_allowed"],
                cap.supports_persistent_maps,
                "Smart Map learning",
            )
            desired["pmapLearningAllowed"] = map_learning_allowed
            checks.append(
                lambda settings: (
                    settings.map_learning_allowed is map_learning_allowed
                )
            )
        if "continuous_learning_allowed" in preferences:
            continuous_learning_allowed = _switch(
                preferences["continuous_learning_allowed"],
                cap.supports_continuous_learning,
                "Continuous learning",
            )
            desired["pmapCL"] = continuous_learning_allowed
            checks.append(
                lambda settings: (
                    settings.continuous_learning_allowed
                    is continuous_learning_allowed
                )
            )
        if "wifi_device_localization_allowed" in preferences:
            wifi_device_localization_allowed = _switch(
                preferences["wifi_device_localization_allowed"],
                cap.supports_wifi_device_localization,
                "Wi-Fi device localization",
            )
            desired["wDevLoc"] = wifi_device_localization_allowed
            checks.append(
                lambda settings: (
                    settings.wifi_device_localization_allowed
                    is wifi_device_localization_allowed
                )
            )
        if "ble_device_localization_allowed" in preferences:
            ble_device_localization_allowed = _switch(
                preferences["ble_device_localization_allowed"],
                cap.supports_ble_device_localization,
                "Bluetooth LE device localization",
            )
            desired["bleDevLoc"] = ble_device_localization_allowed
            checks.append(
                lambda settings: (
                    settings.ble_device_localization_allowed
                    is ble_device_localization_allowed
                )
            )
        if "tile_scan_allowed" in preferences:
            # Android writes wTileScan but reads tileScan.
            tile_scan_allowed = _switch(
                preferences["tile_scan_allowed"],
                cap.supports_tile_scan,
                "Tile scan",
            )
            desired["wTileScan"] = tile_scan_allowed
            checks.append(
                lambda settings: (
                    settings.tile_scan_allowed is tile_scan_allowed
                )
            )
        if not desired:
            raise ValueError("Supply at least one setting")
        await self._update_shadow(robot, "rw-settings", desired)
        return lambda settings: all(check(settings) for check in checks)

    async def _update_shadow(
        self,
        robot: AccountRobot,
        shadow: str,
        desired: ScheduleFields | SettingsFields[bool] | VoiceChange,
    ) -> None:
        name = shadow if robot.supports_named_shadows else None
        topic = (
            shadow_topic(self._iot_topic_prefix, robot.robot_id, name)
            + "/update"
        )
        payload = json.dumps({"state": {"desired": desired}}).encode()
        await self._publisher.publish(topic, payload, qos=1, retain=False)

    async def send_dock(
        self, state: CurrentState, control: DockControl
    ) -> None:
        """Request a dock action using the reporting robot's latest snapshot.

        Checks dock support only. Acknowledgment confirms broker receipt.
        Check subsequent dock state for progress and errors.
        """
        if not state.robot_id:
            raise ValueError("A robot-scoped current state is required")
        supported = state.dock.supported_commands if state.dock else None
        if supported is None:
            raise ValueError("No known dock was reported")
        if control not in supported:
            raise ValueError("The dock did not report support for this action")
        await self.publish_command(
            state.robot_id, {"command": control.value[0]}
        )

    async def start_mapping_run(
        self,
        robot: AccountRobot,
        *,
        smart_map: SmartMap | None = None,
        enable_map_learning: bool,
        clean: bool = False,
    ) -> None:
        if clean and smart_map is None:
            raise ValueError("Cleaning during mapping requires a map")
        command: CommandPayload = {"command": "train"}
        if smart_map is not None:
            validate_map(robot, smart_map)
            if enable_map_learning:
                raise ValueError(
                    "An additional run cannot change map learning"
                )
            if smart_map.adjusted_learning_percent != 100:
                raise ValueError(
                    "An additional run requires 100% map learning"
                )
            if clean:
                if robot.supports_mopping:
                    raise ValueError(
                        "Extra cleaning is unavailable on mop-capable robots"
                    )
                if not robot.supports_vacuuming:
                    raise ValueError("Extra cleaning requires vacuum support")
                command["command"] = Control.START.value
            command["pmap_id"] = smart_map.version.map_id
            # Android passes the active revision to setPersistentMapUserVersionId.
            command["user_pmapv_id"] = smart_map.version.version_id
            command["params"] = {"learnOneMore": 1}
        elif enable_map_learning:
            _ = await self.update_settings(robot, map_learning_allowed=True)
        await self.publish_command(robot.robot_id, command)

    async def skip(self, robot: AccountRobot) -> None:
        """Request a skip on a compatible robot. Mission state may prevent it."""
        if robot.capabilities.supports_skip is not True:
            raise ValueError("Skip support is required")
        await self.publish_command(robot.robot_id, {"command": "skip"})

    async def clean_rooms(
        self,
        robot: AccountRobot,
        smart_map: SmartMap,
        room_ids: list[str] | tuple[str, ...],
        *,
        ordered: bool,
    ) -> None:
        """Request rooms from one map version using the Classic region command.

        Set ordered to request the supplied sequence. Completion confirms
        broker acknowledgment only. Firmware may ignore the map version.
        """
        command = room_command(robot, smart_map, room_ids, ordered)
        await self.publish_command(robot.robot_id, command)

    async def clean_areas(
        self,
        robot: AccountRobot,
        smart_map: SmartMap,
        targets: list[AreaTarget] | tuple[AreaTarget, ...],
        *,
        ordered: bool,
        preferences: CleaningPreferences | None = None,
    ) -> None:
        """Start a mission on robots supporting typed room and zone targets.

        Use AreaType.ROOM or AreaType.ZONE for each target. Older firmware
        may interpret every ID as a room. Completion confirms broker receipt.
        """
        await self.start_prepared(
            prepare_cleaning(
                Cleaning(
                    robot=robot,
                    smart_map=smart_map,
                    targets=tuple(targets),
                    ordered=ordered,
                    preferences=preferences,
                )
            )
        )

    async def publish_command(
        self, robot_id: str, command: CommandPayload
    ) -> None:
        topic = thing_topic(self._prefix, robot_id) + "/cmd"
        body = remote_command(command)
        await self._publisher.publish(
            topic, json.dumps(body).encode(), qos=1, retain=False
        )
