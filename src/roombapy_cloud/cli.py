"""Inspect a Classic account without changing robot settings."""

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Iterable
from contextlib import aclosing
from enum import Enum
from getpass import getpass
from typing import TYPE_CHECKING

from . import _cli_json as output
from ._cloud import MAX_HISTORY_REPORTS, HistoryLimit, history_limit
from .account import AccountRobot, resolve_robot
from .area_history import AreaHistory
from .commands import AreaType, MissionInitiator
from .discovery import normalize_country
from .docks import DockState
from .estimates import TimeEstimate, estimates_by_area
from .exceptions import AmbiguousTargetError, RoombaCloudError
from .households import DoNotDisturbSchedule
from .missions import RoomVisit, TimelineMarker
from .modes import MissionPhase
from .roomba import RobotUpdate, RoombaCloudClient
from .schedules import ScheduleEntry
from .scores import CleanScoreError

if TYPE_CHECKING:
    from .maps import MapVersion, SmartMap
    from .missions import Mission
    from .team_status import TeamRun, TeamSnapshot


def _measurement(value: int | None, unit: str) -> str:
    return "unknown" if value is None else f"{value}{unit}"


def _limit(text: str) -> HistoryLimit:
    try:
        return history_limit(
            int(text) if text.isascii() and text.isdecimal() else text
        )
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _choices(values: Iterable[Enum] | None) -> str:
    if values is None:
        return "unknown"
    return (
        ", ".join(
            (item.name or "unknown")
            .lower()
            .replace("_", " ")
            .replace("|", " + ")
            for item in values
        )
        or "none"
    )


def _show_capabilities(robot: AccountRobot) -> None:
    cap = robot.capabilities
    for label, supported in (
        ("Vacuuming", robot.supports_vacuuming),
        ("Mopping", robot.supports_mopping),
        ("Mowing", robot.supports_mowing),
        ("Persistent maps", cap.supports_persistent_maps),
        ("Cleaning zones", cap.supports_clean_zones),
        ("Room ordering", cap.supports_room_ordering),
        ("Skip", cap.supports_skip),
        ("Mission timeline", cap.supports_mission_timeline),
        ("Multiple starts per day", cap.supports_multiple_schedules),
        ("Scheduled preferences", cap.supports_schedule_preferences),
        ("Smart Clean", cap.supports_smart_clean),
        ("Teaming", cap.supports_teaming),
    ):
        print(
            f"  {label}  "
            + {True: "yes", False: "no", None: "unknown"}[supported]
        )
    print("  Default pass choices ", _choices(robot.cleaning_pass_options))
    print("  Per-run pass choices ", _choices(robot.mission_pass_options))
    print("  Cleaning modes ", _choices(robot.cleaning_mode_options))
    print("  Suction levels ", _choices(robot.suction_level_options))


def _estimate_label(estimate: TimeEstimate) -> str:
    options: list[str] = []
    params = estimate.parameters
    if params:
        if params.passes:
            options.append(f"{params.passes.name.lower()} pass")
        if params.operating_mode is not None:
            options.append(_choices([params.operating_mode]))
        if params.vacuum_power:
            options.append(f"{params.vacuum_power.name.lower()} power")
    return " ".join([*options, f"{estimate.minutes} min"])


async def _show_maps(
    client: RoombaCloudClient,
    robot: AccountRobot,
    show_estimates: bool,
    json_output: bool,
) -> None:
    supported = robot.capabilities.supports_persistent_maps
    if supported is not True:
        if json_output:
            output.emit(robot, supported=supported, maps=None)
            return
        print(
            "  Map support unknown"
            if supported is None
            else "  Persistent maps unsupported"
        )
        return
    floors = await client.smart_maps(robot)
    if not floors and not json_output:
        print("  No maps")
        return
    estimates = (
        await client.time_estimates(robot) if show_estimates and floors else ()
    )
    records: list[dict[str, object]] = []
    for floor in floors:
        record: dict[str, object] = {"name": floor.name}
        if not json_output:
            print(" ", floor.name or "Unnamed map")
        by_area = estimates_by_area(
            estimates, robot_id=robot.robot_id, map_id=floor.version.map_id
        )
        for key_name, label, kind, areas in (
            ("rooms", "Rooms", AreaType.ROOM, floor.rooms),
            ("zones", "Zones", AreaType.ZONE, floor.zones),
            ("keep_out_zones", "Keep-out zones", None, floor.keep_out_zones),
        ):
            if json_output:
                record[key_name] = (
                    None
                    if areas is None
                    else [
                        {
                            "name": name,
                            "estimates": [
                                output.estimate(v)
                                for v in by_area.get((kind, key), {}).values()
                            ],
                        }
                        if show_estimates and kind is not None
                        else {"name": name}
                        for key, name in areas.items()
                    ]
                )
            elif show_estimates and kind and areas:
                print("   ", label)
                for key, name in areas.items():
                    variants = by_area.get((kind, key), {})
                    durations = ", ".join(
                        _estimate_label(v) for v in variants.values()
                    )
                    print(
                        f"      {name or 'unnamed'}  {durations or 'unknown'}"
                    )
            else:
                names = (
                    "unknown"
                    if areas is None
                    else ", ".join(
                        name or "unnamed" for name in areas.values()
                    )
                )
                print(f"    {label}  {names or 'none'}")
        if json_output:
            records.append(record)
    if json_output:
        output.emit(robot, supported=True, maps=records)


async def _show_schedule(
    client: RoombaCloudClient,
    robot: AccountRobot,
    show_estimates: bool,
    json_output: bool,
) -> None:
    schedule = await client.schedule(
        robot, resolve_names=True, include_hold=True
    )
    estimates = (
        await client.time_estimates(robot)
        if show_estimates and schedule.entries
        else None
    )
    if json_output:
        output.emit(
            robot,
            on_hold=schedule.on_hold,
            entries=None
            if schedule.entries is None
            else [output.cleaning(e, estimates) for e in schedule.entries],
        )
        return
    if schedule.entries is None:
        print("  Schedule unavailable")
        return
    if not schedule.entries:
        print("  No scheduled cleanings")
        return
    print(
        "  Schedule hold ",
        {True: "on", False: "off", None: "unknown"}[schedule.on_hold],
    )
    for entry in schedule.entries:
        days = ", ".join(day.name.title() for day in sorted(entry.days))
        stamp = entry.local_time.isoformat(timespec="minutes")
        frequency = "weekly" if entry.repeats_weekly else "once"
        switch = "enabled" if entry.enabled else "disabled"
        line = f"  {days}  {stamp}  {frequency}  {switch}"
        _print_cleaning(line, entry, estimates)


async def _show_household_schedules(
    client: RoombaCloudClient, *, quiet_hours: bool, json_output: bool
) -> None:
    robots = {robot.robot_id: robot for robot in await client.robots()}
    homes = await client.households()
    if not homes:
        if json_output:
            output.emit(households=[])
        else:
            print("No households")
        return
    favorites = () if quiet_hours else await client.favorites()
    households: list[dict[str, object]] = []
    for home in homes:
        schedules: list[dict[str, object]] = []
        if not json_output:
            print(home.name or "Unnamed household")
        entries = (
            await client.do_not_disturb_schedules(home)
            if quiet_hours
            else await client.smart_clean_schedules(home, favorites=favorites)
        )
        if not entries and not json_output:
            print("  No schedules")
        for entry in entries:
            robot = robots.get(entry.robot_id)
            robot_name = robot.name if robot is not None else None
            start = entry.local_time.isoformat(timespec="minutes")
            name: str | None
            extra: dict[str, object]
            if isinstance(entry, DoNotDisturbSchedule):
                end = entry.end_time.isoformat(timespec="minutes")
                extra = {"end_time": end}
                detail = f"{start}-{end}"
                name = entry.name
            else:
                name = entry.name or (
                    entry.favorite.name if entry.favorite is not None else None
                )
                extra = {"timebox_minutes": entry.timebox_minutes}
                detail = start
                if entry.timebox_minutes is not None:
                    detail += f" ({entry.timebox_minutes} min)"
            if json_output:
                schedules.append(
                    {
                        "robot": robot_name,
                        "name": name,
                        "days": [
                            day.name.lower() for day in sorted(entry.days)
                        ],
                        "local_time": start,
                        "enabled": entry.enabled,
                        "repeats_weekly": entry.repeats_weekly,
                        **extra,
                    }
                )
                continue
            days = ", ".join(day.name.title() for day in sorted(entry.days))
            frequency = "weekly" if entry.repeats_weekly else "once"
            switch = "enabled" if entry.enabled else "disabled"
            print(
                f"  {robot_name or 'Unknown robot'}",
                name or "Unnamed schedule",
                days,
                detail,
                frequency,
                switch,
                sep=" · ",
            )
        if json_output:
            households.append({"name": home.name, "schedules": schedules})
    if json_output:
        output.emit(households=households)


async def _show_clean_scores(
    client: RoombaCloudClient,
    robots: Iterable[AccountRobot],
    json_output: bool,
) -> None:
    maps: list[SmartMap] = []
    for robot in robots:
        if robot.capabilities.supports_persistent_maps is True:
            maps.extend(await client.smart_maps(robot))
    if not maps:
        if json_output:
            output.emit(maps=[])
        else:
            print("No maps available for scores")
        return
    scores = await client.clean_scores(maps)
    records: list[dict[str, object]] = []
    for result in scores.maps:
        if isinstance(result, CleanScoreError):
            if json_output:
                records.append({"error_code": result.code, "rooms": None})
            else:
                print("  Map score unavailable:", result.code)
            continue
        names = {
            floor.name
            for floor in maps
            if floor.version == result.version
            and floor.user_map_version_id == result.user_map_version_id
        }
        name = names.pop() if len(names) == 1 else None
        if json_output:
            records.append(
                {
                    "name": name,
                    "rooms": [
                        {
                            "name": room.name,
                            "score": room.score,
                            "updated_at": room.updated_at.isoformat(),
                        }
                        for room in result.rooms
                    ],
                }
            )
            continue
        print(name or "Unnamed map revision")
        for room in result.rooms:
            score = "unknown" if room.score is None else f"{room.score:g}"
            print(
                f"  {room.name or 'Unnamed room'}",
                score,
                room.updated_at.isoformat(),
                sep=" · ",
            )
    returned = {
        result.map_id
        if isinstance(result, CleanScoreError)
        else result.version.map_id
        for result in scores.maps
    }
    for map_id in dict.fromkeys(floor.version.map_id for floor in maps):
        if map_id not in returned:
            if json_output:
                records.append({"rooms": None, "reported": False})
            else:
                print("  Map score not reported")
    if json_output:
        output.emit(maps=records)


async def _show_upcoming(
    client: RoombaCloudClient,
    robot: AccountRobot,
    show_estimates: bool,
    check_quiet_hours: bool,
    json_output: bool,
) -> None:
    starts = await client.upcoming_cleanings(
        robot, resolve_names=True, include_quiet_hours=check_quiet_hours
    )
    estimates = (
        await client.time_estimates(robot)
        if show_estimates and starts
        else None
    )
    if json_output:
        records: list[dict[str, object]] = []
        for start in starts or ():
            record = output.cleaning(start.entry, estimates)
            record["starts_at"] = start.starts_at.isoformat()
            if check_quiet_hours:
                record["during_quiet_hours"] = start.during_quiet_hours
            records.append(record)
        output.emit(robot, upcoming=None if starts is None else records)
        return
    if starts is None:
        print("  Upcoming times unavailable")
        return
    if not starts:
        print("  No active scheduled cleanings")
        return
    for start in starts:
        stamp = start.starts_at.isoformat(sep=" ", timespec="minutes")
        frequency = "weekly" if start.entry.repeats_weekly else "once"
        line = f"  {stamp}  {frequency}"
        if check_quiet_hours:
            line += (
                "  "
                + {
                    True: "during quiet hours",
                    False: "outside quiet hours",
                    None: "quiet hours unknown",
                }[start.during_quiet_hours]
            )
        _print_cleaning(line, start.entry, estimates)


def _print_cleaning(
    line: str, entry: ScheduleEntry, estimates: list[TimeEstimate] | None
) -> None:
    if estimates is not None:
        line += "  " + _measurement(entry.estimated_minutes(estimates), " min")
    print(line)
    if entry.command.targets:
        print(
            "   ",
            ", ".join(
                target.name or "unnamed area"
                for target in entry.command.targets
            ),
        )


async def _show_timeline(
    client: RoombaCloudClient, robot: AccountRobot, json_output: bool
) -> None:
    supported = robot.capabilities.supports_mission_timeline
    if supported is not True:
        if json_output:
            output.emit(robot, supported=supported, timeline=None)
            return
        print(
            "  Timeline support unknown"
            if supported is None
            else "  Timeline unsupported"
        )
        return
    try:
        timeline = await client.mission_timeline(
            robot, timeout=15, resolve_names=True, include_estimate=True
        )
    except TimeoutError:
        if json_output:
            output.emit(robot, supported=True, timeline=None, error="timeout")
            return
        print("  No timeline reply within 15 seconds")
        return
    if json_output:
        output.emit(robot, supported=True, timeline=output.timeline(timeline))
        return
    print(f"  Mission {timeline.number}")
    if timeline.active_area_command is not None:
        estimate = timeline.time_estimate
        remaining = (
            "updating"
            if estimate is not None and estimate.updating
            else _measurement(timeline.estimated_minutes_remaining, " min")
        )
        print(f"  Estimated cleaning left  {remaining}")
    for event in timeline.current_events or ():
        if event.kind is TimelineMarker.PLAN:
            continue
        if event.kind is TimelineMarker.FINISH:
            print("    Finished")
            continue
        label = (
            event.raw_kind
            if event.kind is TimelineMarker.UNKNOWN
            else event.kind.name.replace("_", " ").capitalize()
        )
        detail = event.name
        if event.travel is not None:
            detail = event.travel.name or event.travel.destination
        elif event.error_code is not None:
            detail = str(event.error_code)
        print(f"    {label}  {detail or ''}".rstrip())
    plan = timeline.area_plan
    if plan is None:
        print("  No remaining area plan reported")
        return
    print(
        "  Remaining areas in order" if plan.ordered else "  Remaining areas"
    )
    for area in plan.areas:
        print(f"    {area.kind.name.title()}  {area.name or 'unnamed'}")


async def _show_favorites(
    client: RoombaCloudClient,
    show_areas: bool,
    show_estimates: bool,
    json_output: bool,
) -> None:
    favorites = await client.favorites(resolve_names=show_areas)
    if not favorites and not json_output:
        print("No favorites")
        return
    robots = {}
    if favorites and (show_areas or show_estimates):
        robots = {r.robot_id: r for r in await client.robots()}
    estimates: dict[str, list[TimeEstimate]] = {}
    records: list[dict[str, object]] = []
    for favorite in favorites:
        record: dict[str, object] = {"name": favorite.name}
        line = favorite.name or "Unnamed favorite"
        if show_estimates:
            minutes = None
            if len(favorite.commands) == 1:
                robot_id = favorite.commands[0].robot_id
                if robot_id and robot_id in robots:
                    if robot_id not in estimates:
                        estimates[robot_id] = await client.time_estimates(
                            robots[robot_id]
                        )
                    minutes = favorite.estimated_minutes(estimates[robot_id])
            if json_output:
                record["estimated_minutes"] = minutes
            else:
                line += "  " + _measurement(minutes, " min")
        if json_output:
            if show_areas:
                record["commands"] = [
                    {
                        "robot": output.robot_info(
                            robots.get(c.robot_id) if c.robot_id else None
                        ),
                        "select_all": c.select_all,
                        "targets": output.targets(c),
                    }
                    for c in favorite.commands
                ]
            records.append(record)
            continue
        print(line)
        if not show_areas:
            continue
        for cleaning in favorite.commands:
            owner = (
                robots.get(cleaning.robot_id) if cleaning.robot_id else None
            )
            print(" ", (owner.name or owner.sku) if owner else "Unknown robot")
            if cleaning.select_all and not cleaning.targets:
                print("    Whole home")
            for area in cleaning.targets or ():
                label = (
                    area.kind.name.title()
                    if isinstance(area.kind, AreaType)
                    else "Area"
                )
                print(f"    {label}  {area.name or 'unnamed'}")
    if json_output:
        output.emit(favorites=records)


def _show_area_summary(
    history: AreaHistory, robot: AccountRobot, json_output: bool
) -> None:
    if not json_output:
        print(
            f"  Reports {history.report_count}  "
            + f"Missing timelines {history.missing_timelines}"
        )
    records: list[dict[str, object]] = []
    revisions: dict[MapVersion, int] = {}
    for area in history.areas:
        revision = revisions.setdefault(area.version, len(revisions) + 1)
        outcomes = Counter(
            visit.status.value if visit.status else "unknown"
            for visit in area.visits
        )
        if json_output:
            records.append(
                {
                    "revision": revision,
                    "kind": area.kind.name.lower(),
                    "name": area.name,
                    "net_seconds": area.net_visit_time.total_seconds(),
                    "outcomes": outcomes,
                }
            )
            continue
        counts = ", ".join(f"{n} {status}" for status, n in outcomes.items())
        print(
            f"    Map revision {revision}  {area.kind.name.title()}  "
            + f"{area.name or 'unnamed'}  {area.net_visit_time}  {counts}"
        )
    if json_output:
        output.emit(
            robot,
            report_count=history.report_count,
            missing_timelines=history.missing_timelines,
            areas=records,
        )


def _mission_summary(mission: "Mission") -> str:
    start = mission.started_at
    stamp = start.isoformat() if start else "unknown start"
    duration = _measurement(mission.cleaning_minutes, " min")
    return f"{stamp}  {duration}"


async def _show_history(
    client: RoombaCloudClient,
    robot: AccountRobot,
    limit: HistoryLimit,
    show_areas: bool,
    json_output: bool,
) -> None:
    missions = await client.mission_history(
        robot,
        limit=limit,
        resolve_names="historical" if show_areas else False,
    )
    if json_output:
        output.emit(
            robot,
            missions=[output.mission(m, areas=show_areas) for m in missions],
        )
        return
    for mission in missions:
        print(f"  {_mission_summary(mission)}")
        if not show_areas:
            continue
        if mission.visits is None:
            print("    No visit timeline reported")
        elif not mission.visits:
            print("    No room or zone visits reported")
        else:
            for visit in mission.visits:
                label = "Room" if isinstance(visit, RoomVisit) else "Zone"
                status = visit.status.value if visit.status else "unknown"
                print(
                    f"    {label}  {visit.name or 'unnamed'}  {visit.net_elapsed}  {status}"
                )


def _show_team_run(run: "TeamRun") -> None:
    print(
        f"  {run.report.status}  {_measurement(run.cleaning_minutes, ' min')}"
    )
    if run.report.details:
        print("    " + ", ".join(run.report.details))
    for label, robot, matches in (
        ("Vacuum", run.vacuum, run.vacuum_missions),
        ("Mop", run.mop, run.mop_missions),
    ):
        name = (robot.name or robot.sku) if robot else "unavailable"
        print(f"    {label}  {name}")
        if matches is None:
            print("      No mission reference or account robot")
        elif not matches:
            print("      No match in this history window")
        else:
            for mission in matches:
                print(f"      {_mission_summary(mission)}")


def _show_pair(vacuum: AccountRobot, mop: AccountRobot) -> None:
    print(
        f"Vacuum  {vacuum.name or vacuum.sku}  then mop  {mop.name or mop.sku}"
    )


def _show_team_status(team: "TeamSnapshot") -> None:
    verdict = {True: "yes", False: "no", None: "unknown"}
    print(f"  Primary idle and ready  {verdict[team.primary_ready]}")
    print(f"  Matching team IDs  {verdict[team.matching_team_ids]}")
    for label, state, connection in (
        ("Vacuum", team.vacuum_state, team.vacuum_connection),
        ("Mop", team.mop_state, team.mop_connection),
    ):
        connected = connection.connected if connection else None
        print(
            f"  {label}  {state.timestamp.isoformat()}  "
            + f"Connected  {verdict[connected]}"
        )
        event = state.teaming
        if event is not None:
            stamp = event.reported_at
            print(
                f"    {event.status or 'unknown'}  "
                + f"{stamp.isoformat() if stamp else 'unknown time'}  "
                + f"Active at snapshot  {verdict[state.teaming_in_progress]}"
            )


async def _show_dock_history(
    client: RoombaCloudClient, robot: AccountRobot, json_output: bool
) -> None:
    history = await client.dock_history(robot)
    if json_output:
        output.emit(robot, **output.dock_history(history))
        return
    print(
        "  Lifetime evacuations",
        _measurement(history.lifetime_evacuations, ""),
    )
    if history.reports is None:
        print("  Evacuation reports unavailable")
    elif not history.reports:
        print("  No evacuation reports")
    else:
        for report in history.reports:
            state = report.dock_state
            label = (
                state.name.lower()
                if isinstance(state, DockState)
                else str(state)
            )
            mission = _measurement(report.mission_number, "")
            source = (
                report.raw_initiator
                if report.initiator is MissionInitiator.UNKNOWN
                else report.initiator.value
            )
            print(
                f"  {report.reported_at.isoformat()}  {source}  "
                + f"{label}  Mission {mission}  Bin full {'yes' if report.full else 'no'}"
            )


async def _show_software(
    client: RoombaCloudClient, robot: AccountRobot, json_output: bool
) -> None:
    software = await client.software(robot)
    if json_output:
        output.emit(robot, software=output.software(software))
        return
    print(
        "  Installed firmware",
        software.version if software.version is not None else "unknown",
    )
    print("  Audio version", _measurement(software.audio_version, ""))
    if software.last_updated_at is not None:
        print("  Last update", software.last_updated_at.isoformat())
    if software.update_status is not None:
        print("  Update status", software.update_status.value)
    if software.update_error_code is not None:
        print("  Update error", software.update_error_code)
    if software.update_origin is not None:
        print("  Update origin", software.update_origin.value)
    components = software.components
    if components is None:
        return
    for label, version in (
        ("Mobility", components.mobility),
        ("Mobility bootloader", components.mobility_bootloader),
        ("Navigation", components.navigation),
        ("Power", components.power),
        ("Safety", components.safety),
        ("Bumper", components.bumper),
        ("AOA", components.aoa),
        ("Camera", components.camera),
        ("Linux", components.linux),
        ("Connectivity", components.connectivity),
    ):
        if version is not None:
            print(f"  {label}  {version}")
    if components.parcels is not None:
        for name, version in components.parcels.items():
            print(f"  Parcel {name}  {version}")


async def _show_notifications(
    client: RoombaCloudClient, robot: AccountRobot, json_output: bool
) -> None:
    notifications = await client.notifications(robot)
    if json_output:
        output.emit(
            robot,
            notifications=[
                {
                    "starts_at": n.starts_at.isoformat(),
                    "kind": n.raw_kind,
                    "state": n.state,
                }
                for n in notifications
            ],
        )
        return
    if not notifications:
        print("  No notifications reported")
    for item in notifications:
        print(
            f"  {item.starts_at.isoformat()}  {item.raw_kind}  {item.state.value}"
        )


async def _selected_robot(
    client: RoombaCloudClient, name: str
) -> AccountRobot:
    robots = await client.robots()
    try:
        return resolve_robot(robots, name)
    except AmbiguousTargetError as exc:
        raise SystemExit(
            f"Robot name is ambiguous; {len(exc.candidates)} robots match"
        ) from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


def _print_state(update: RobotUpdate, *, json_output: bool) -> None:
    robot = update.robot
    state = update.state
    if json_output:
        output.emit(
            robot,
            coalesced=update.coalesced,
            error=str(update.error) if update.error is not None else None,
            state=output.state(state),
        )
        return
    print(robot.name or "Unnamed robot", robot.sku)
    if update.error is not None:
        print("  Unavailable:", update.error, flush=True)
        return
    assert state is not None
    print("  Battery", _measurement(state.battery_percent, "%"))
    if state.mission:
        phase = state.mission.phase
        label = phase.name.replace("_", " ").capitalize()
        if phase is MissionPhase.UNKNOWN:
            label = f"Unknown ({state.mission.raw_phase})"
        print("  Phase", label)
    if state.dock is not None:
        commands = state.dock.supported_commands
        print(
            "  Dock commands ",
            _choices(
                None
                if commands is None
                else sorted(commands, key=lambda c: c.name)
            ),
        )
    sys.stdout.flush()


async def _show(
    client: RoombaCloudClient,
    command: str,
    *,
    limit: HistoryLimit = MAX_HISTORY_REPORTS,
    show_areas: bool = False,
    area_summary: bool = False,
    show_estimates: bool = False,
    check_quiet_hours: bool = False,
    show_status: bool = False,
    team_history: str | None = None,
    alerts_only: bool = False,
    robot_name: str | None = None,
    json_output: bool = False,
) -> None:
    async with client:
        if command == "teams":
            if team_history is not None:
                robot = await _selected_robot(client, team_history)
                if robot.capabilities.supports_teaming is False:
                    raise SystemExit("This robot does not support teaming")
                runs = await client.team_history(robot, limit=limit)
                if json_output:
                    output.emit(
                        robot, runs=[output.team_run(run) for run in runs]
                    )
                    return
                if not runs:
                    print("No team runs reported")
                for run in runs:
                    _show_team_run(run)
                return
            if show_status:
                reports = await client.team_statuses()
                if json_output:
                    output.emit(
                        teams=[
                            output.team_status(report) for report in reports
                        ]
                    )
                    return
                for report in reports:
                    _show_pair(report.vacuum, report.mop)
                    _show_team_status(report)
                found = bool(reports)
            else:
                pairs = await client.teaming_pairs()
                if json_output:
                    output.emit(
                        teams=[
                            {
                                "vacuum": output.robot_info(vacuum),
                                "mop": output.robot_info(mop),
                            }
                            for vacuum, mop in pairs
                        ]
                    )
                    return
                for vacuum, mop in pairs:
                    _show_pair(vacuum, mop)
                found = bool(pairs)
            if not found:
                print("No confirmed vacuum and mop pairs")
            return
        if command == "favorites":
            await _show_favorites(
                client, show_areas, show_estimates, json_output
            )
            return

        if command in ("quiet-hours", "smart-clean-schedules"):
            await _show_household_schedules(
                client,
                quiet_hours=command == "quiet-hours",
                json_output=json_output,
            )
            return

        if command == "watch":
            if robot_name is None:
                async with aclosing(client.watch_all()) as updates:
                    async for update in updates:
                        _print_state(update, json_output=json_output)
            else:
                robot = await _selected_robot(client, robot_name)
                async with aclosing(client.watch(robot)) as states:
                    async for state in states:
                        _print_state(
                            RobotUpdate(robot, state, None, 0),
                            json_output=json_output,
                        )
            return

        robots = (
            await client.robots()
            if robot_name is None
            else [await _selected_robot(client, robot_name)]
        )
        if command == "clean-scores":
            await _show_clean_scores(client, robots, json_output)
            return
        if command == "state":
            for update in await client.states(robots):
                _print_state(update, json_output=json_output)
            return
        for robot in robots:
            if not json_output:
                print(robot.name or "Unnamed robot", robot.sku)
            if command == "robots":
                if json_output:
                    output.emit(robot)
            elif command == "capabilities":
                if json_output:
                    output.emit(robot, capabilities=output.capabilities(robot))
                else:
                    _show_capabilities(robot)
            elif command == "history" and area_summary:
                _show_area_summary(
                    await client.area_history(
                        robot, limit=limit, resolve_names="historical"
                    ),
                    robot,
                    json_output,
                )
            elif command == "history":
                await _show_history(
                    client, robot, limit, show_areas, json_output
                )
            elif command == "maps":
                await _show_maps(client, robot, show_estimates, json_output)
            elif command == "timeline":
                await _show_timeline(client, robot, json_output)
            elif command == "schedule":
                await _show_schedule(
                    client, robot, show_estimates, json_output
                )
            elif command == "upcoming":
                await _show_upcoming(
                    client,
                    robot,
                    show_estimates,
                    check_quiet_hours,
                    json_output,
                )
            elif command == "software":
                await _show_software(client, robot, json_output)
            elif command == "dock-history":
                await _show_dock_history(client, robot, json_output)
            elif command == "notifications":
                await _show_notifications(client, robot, json_output)
            elif command == "lifetime":
                totals = await client.lifetime(robot)
                if json_output:
                    output.emit(
                        robot,
                        runtime_minutes=totals.runtime_minutes,
                        cleaning_jobs=totals.cleaning_jobs,
                        area_sqft=totals.area_sqft,
                    )
                    continue
                print(
                    "  Runtime", _measurement(totals.runtime_minutes, " min")
                )
                print("  Jobs", _measurement(totals.cleaning_jobs, ""))
                print("  Area", _measurement(totals.area_sqft, " ft²"))
            elif command == "maintenance" and alerts_only:
                alerts = await client.maintenance_alerts(robot)
                if json_output:
                    output.emit(
                        robot,
                        alerts=[
                            {
                                "name": a.name,
                                "location": a.location,
                                "life": output.part_life(a.life),
                            }
                            for a in alerts
                        ],
                    )
                    continue
                if not alerts:
                    print("  No critical counters reported")
                for alert in alerts:
                    life = alert.life
                    location = alert.location or "unknown location"
                    name = alert.name or (
                        "Multiple matches" if alert.parts else "Unlisted part"
                    )
                    remaining = _measurement(life.remaining, f" {life.unit}")
                    print(
                        f"  {name}  {location}  counter {life.counter}  remaining {remaining}"
                    )
            elif command == "maintenance":
                parts = await client.maintenance_parts(
                    robot, include_life=True
                )
                if json_output:
                    output.emit(
                        robot,
                        parts=[
                            {
                                "name": p.name,
                                "location": p.location,
                                "life": output.part_life(p.life),
                            }
                            for p in parts
                        ],
                    )
                    continue
                if not parts:
                    print("  No maintenance parts")
                for part in parts:
                    health = part.life.health.value if part.life else "unknown"
                    print(f"  {part.name}  {health}")


class _Arguments(argparse.Namespace):
    def __init__(self) -> None:
        super().__init__()
        self.command: str
        self.country: str | None
        self.robot: str | None
        self.json: bool
        self.limit: HistoryLimit | None
        self.area_summary: bool
        self.areas: bool
        self.estimates: bool
        self.quiet_hours: bool
        self.alerts: bool
        self.history: str | None
        self.status: bool


def main() -> None:
    """Prompt for credentials without putting the password in shell history."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "robots",
            "capabilities",
            "teams",
            "history",
            "timeline",
            "maps",
            "favorites",
            "schedule",
            "quiet-hours",
            "smart-clean-schedules",
            "clean-scores",
            "upcoming",
            "state",
            "watch",
            "software",
            "lifetime",
            "dock-history",
            "notifications",
            "maintenance",
        ),
    )
    parser.add_argument(
        "--robot",
        metavar="NAME",
        help="Inspect only the robot with this exact name",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output JSON Lines, one record per robot, update or account result",
    )
    parser.add_argument(
        "--country",
        type=normalize_country,
        help="Override the system country code",
    )
    parser.add_argument(
        "--limit",
        type=_limit,
        help=(
            f"Reports per robot (1 to {MAX_HISTORY_REPORTS}, default "
            f"{MAX_HISTORY_REPORTS}), past_year or app_default"
        ),
    )
    areas = parser.add_mutually_exclusive_group()
    areas.add_argument(
        "--area-summary",
        action="store_true",
        help="Summarize visits by room or zone. May fetch one map per revision.",
    )
    areas.add_argument(
        "--areas",
        action="store_true",
        help="Show favorite targets or history visits with net times. History may fetch one map per revision.",
    )
    parser.add_argument(
        "--estimates",
        action="store_true",
        help="Show estimated cleaning minutes for mapped areas, favorites or schedules.",
    )
    parser.add_argument(
        "--quiet-hours",
        action="store_true",
        help="Check upcoming starts against household Do Not Disturb periods.",
    )
    parser.add_argument(
        "--alerts",
        action="store_true",
        help="Show critical maintenance counters, including unlisted parts.",
    )
    teams = parser.add_mutually_exclusive_group()
    teams.add_argument(
        "--history",
        metavar="NAME",
        help="Show both sides of team runs for a robot by exact name.",
    )
    teams.add_argument(
        "--status",
        action="store_true",
        help="Read the latest gateway reports for each robot in a supported pair.",
    )
    args = parser.parse_args(namespace=_Arguments())
    if args.robot is not None and args.command in (
        "favorites",
        "teams",
        "quiet-hours",
        "smart-clean-schedules",
    ):
        parser.error(
            "--robot requires a per-robot command; for team history use --history"
        )
    if args.alerts and args.command != "maintenance":
        parser.error("--alerts requires maintenance")
    if args.history is not None and args.command != "teams":
        parser.error("--history requires teams")
    if args.status and args.command != "teams":
        parser.error("--status requires teams")
    if args.quiet_hours and args.command != "upcoming":
        parser.error("--quiet-hours requires upcoming")
    if args.estimates and args.command not in (
        "maps",
        "favorites",
        "schedule",
        "upcoming",
    ):
        parser.error(
            "--estimates requires maps, favorites, schedule or upcoming"
        )
    if args.area_summary and args.command != "history":
        parser.error("--area-summary requires history")
    if args.areas and args.command not in ("favorites", "history"):
        parser.error("--areas is only available for favorites and history")
    if args.limit is None:
        args.limit = MAX_HISTORY_REPORTS
    elif args.command != "history" and args.history is None:
        parser.error("--limit requires history or teams --history")
    if args.json:
        print("Email: ", file=sys.stderr, end="", flush=True)
        email = input().strip()
    else:
        email = input("Email: ").strip()
    password = getpass("Password: ")
    if not email or not password:
        parser.error("Email and password are required")
    client = RoombaCloudClient(email, password, country_code=args.country)
    try:
        asyncio.run(
            _show(
                client,
                args.command,
                limit=args.limit,
                show_areas=args.areas,
                area_summary=args.area_summary,
                show_estimates=args.estimates,
                check_quiet_hours=args.quiet_hours,
                show_status=args.status,
                team_history=args.history,
                alerts_only=args.alerts,
                robot_name=args.robot,
                json_output=args.json,
            )
        )
    except KeyboardInterrupt:
        parser.exit(130)
    except RoombaCloudError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
