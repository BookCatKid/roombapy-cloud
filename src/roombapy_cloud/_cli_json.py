"""Explicit JSON Lines fields for the read-only CLI."""

import json
from collections.abc import Iterable
from enum import Enum
from typing import TYPE_CHECKING

from .commands import AreaType, MissionInitiator
from .docks import DockState
from .missions import RoomVisit

if TYPE_CHECKING:
    from .account import AccountRobot
    from .commands import MissionCommand
    from .docks import DockHistory
    from .estimates import TimeEstimate
    from .maintenance import PartLife
    from .missions import Mission, MissionTimeline
    from .schedules import ScheduleEntry
    from .shadows import CurrentState, RobotConnectivity, RobotSoftware
    from .team_status import TeamRun, TeamSnapshot


def emit(robot: "AccountRobot | None" = None, **fields: object) -> None:
    if robot is not None:
        fields = {"name": robot.name, "sku": robot.sku, **fields}
    print(json.dumps(fields, allow_nan=False), flush=True)


def _choices(options: Iterable[Enum] | None) -> list[str] | None:
    if options is None:
        return None
    return [(item.name or "unknown").lower() for item in options]


def capabilities(robot: "AccountRobot") -> dict[str, object]:
    cap = robot.capabilities
    return {
        "vacuuming": robot.supports_vacuuming,
        "mopping": robot.supports_mopping,
        "mowing": robot.supports_mowing,
        "persistent_maps": cap.supports_persistent_maps,
        "clean_zones": cap.supports_clean_zones,
        "room_ordering": cap.supports_room_ordering,
        "skip": cap.supports_skip,
        "mission_timeline": cap.supports_mission_timeline,
        "multiple_schedules": cap.supports_multiple_schedules,
        "schedule_preferences": cap.supports_schedule_preferences,
        "smart_clean": cap.supports_smart_clean,
        "teaming": cap.supports_teaming,
        "cleaning_pass_options": _choices(robot.cleaning_pass_options),
        "mission_pass_options": _choices(robot.mission_pass_options),
        "cleaning_mode_options": _choices(robot.cleaning_mode_options),
        "suction_level_options": _choices(robot.suction_level_options),
    }


def estimate(value: "TimeEstimate") -> dict[str, object]:
    params = value.parameters
    passes = params.passes if params else None
    power = params.vacuum_power if params else None
    return {
        "minutes": value.minutes,
        "confidence": value.confidence,
        "passes": passes.name.lower() if passes else None,
        "operating_mode": int(params.operating_mode)
        if params and params.operating_mode is not None
        else None,
        "vacuum_power": power.name.lower() if power else None,
    }


def targets(command: "MissionCommand") -> list[dict[str, str | None]] | None:
    if command.targets is None:
        return None
    return [
        {
            "kind": target.kind.name.lower()
            if isinstance(target.kind, AreaType)
            else target.kind,
            "name": target.name,
        }
        for target in command.targets
    ]


def cleaning(
    entry: "ScheduleEntry", estimates: "list[TimeEstimate] | None"
) -> dict[str, object]:
    result: dict[str, object] = {
        "days": [day.name.lower() for day in sorted(entry.days)],
        "local_time": entry.local_time.isoformat(timespec="minutes"),
        "enabled": entry.enabled,
        "repeats_weekly": entry.repeats_weekly,
        "command": entry.command.raw_name,
        "targets": targets(entry.command),
    }
    if estimates is not None:
        result["estimated_minutes"] = entry.estimated_minutes(estimates)
    return result


def mission(item: "Mission", *, areas: bool = False) -> dict[str, object]:
    result: dict[str, object] = {
        "number": item.number,
        "started_at": item.started_at.isoformat() if item.started_at else None,
        "cleaning_minutes": item.cleaning_minutes,
        "outcome": item.outcome_code,
        "completion_status": item.completion_status.name.lower(),
        "error_code": item.error_code,
    }
    if areas:
        result["visits"] = (
            None
            if item.visits is None
            else [
                {
                    "kind": "room" if isinstance(v, RoomVisit) else "zone",
                    "name": v.name,
                    "net_seconds": v.net_elapsed.total_seconds(),
                    "status": v.status,
                    "status_code": v.status_code,
                }
                for v in item.visits
            ]
        )
    return result


def timeline(item: "MissionTimeline") -> dict[str, object]:
    plan = item.area_plan
    return {
        "number": item.number,
        "estimated_minutes_remaining": item.estimated_minutes_remaining,
        "updating": item.time_estimate.updating
        if item.time_estimate
        else None,
        "current_events": None
        if item.current_events is None
        else [
            {
                "kind": event.raw_kind,
                "name": event.name,
                "error_code": event.error_code,
                "destination": event.travel.destination
                if event.travel
                else None,
                "destination_name": event.travel.name
                if event.travel
                else None,
            }
            for event in item.current_events
        ],
        "area_plan": None
        if plan is None
        else {
            "ordered": plan.ordered,
            "areas": [
                {"kind": a.kind.name.lower(), "name": a.name}
                for a in plan.areas
            ],
        },
    }


def robot_info(robot: "AccountRobot | None") -> dict[str, str | None] | None:
    return None if robot is None else {"name": robot.name, "sku": robot.sku}


def team_run(run: "TeamRun") -> dict[str, object]:
    return {
        "status": run.report.status,
        "details": run.report.details,
        "cleaning_minutes": run.cleaning_minutes,
        "vacuum": robot_info(run.vacuum),
        "mop": robot_info(run.mop),
        "vacuum_missions": None
        if run.vacuum_missions is None
        else [mission(m) for m in run.vacuum_missions],
        "mop_missions": None
        if run.mop_missions is None
        else [mission(m) for m in run.mop_missions],
    }


def _partner(
    robot: "AccountRobot",
    state: "CurrentState",
    connection: "RobotConnectivity | None",
) -> dict[str, object]:
    event = state.teaming
    return {
        "name": robot.name,
        "sku": robot.sku,
        "timestamp": state.timestamp.isoformat(),
        "connected": connection.connected if connection else None,
        "status": event.status if event else None,
        "reported_at": event.reported_at.isoformat()
        if event and event.reported_at
        else None,
        "active": state.teaming_in_progress,
    }


def team_status(team: "TeamSnapshot") -> dict[str, object]:
    return {
        "primary_ready": team.primary_ready,
        "matching_team_ids": team.matching_team_ids,
        "vacuum": _partner(
            team.vacuum, team.vacuum_state, team.vacuum_connection
        ),
        "mop": _partner(team.mop, team.mop_state, team.mop_connection),
    }


def dock_history(history: "DockHistory") -> dict[str, object]:
    return {
        "lifetime_evacuations": history.lifetime_evacuations,
        "reports": None
        if history.reports is None
        else [
            {
                "reported_at": r.reported_at.isoformat(),
                "initiator": r.raw_initiator
                if r.initiator is MissionInitiator.UNKNOWN
                else r.initiator,
                "dock_state": r.dock_state.name.lower()
                if isinstance(r.dock_state, DockState)
                else r.dock_state,
                "mission_number": r.mission_number,
                "full": r.full,
            }
            for r in history.reports
        ],
    }


def software(item: "RobotSoftware") -> dict[str, object]:
    c = item.components
    return {
        "version": item.version,
        "audio_version": item.audio_version,
        "last_updated_at": item.last_updated_at.isoformat()
        if item.last_updated_at
        else None,
        "update_status": item.update_status,
        "update_origin": item.update_origin,
        "update_error_code": item.update_error_code,
        "components": None
        if c is None
        else {
            "mobility": c.mobility,
            "mobility_bootloader": c.mobility_bootloader,
            "navigation": c.navigation,
            "power": c.power,
            "safety": c.safety,
            "bumper": c.bumper,
            "aoa": c.aoa,
            "camera": c.camera,
            "linux": c.linux,
            "connectivity": c.connectivity,
            "parcels": dict(c.parcels) if c.parcels is not None else None,
        },
    }


def part_life(life: "PartLife | None") -> dict[str, object] | None:
    if life is None:
        return None
    return {
        "health": life.health.value,
        "counter": life.counter,
        "remaining": life.remaining,
        "unit": life.unit,
    }


def state(item: "CurrentState | None") -> dict[str, object] | None:
    if item is None:
        return None
    mission = item.mission
    dock = item.dock
    return {
        "timestamp": item.timestamp.isoformat(),
        "source": item.source.value,
        "battery_percent": item.battery_percent,
        "bin_present": item.bin_present,
        "bin_full": item.bin_full,
        "tank_level": item.tank_level,
        "mission": None
        if mission is None
        else {
            "number": mission.number,
            "cycle": mission.raw_cycle,
            "phase": mission.raw_phase,
            "error_code": mission.error_code,
        },
        "dock": None
        if dock is None
        else {
            "known": dock.known,
            "state": dock.state,
            "error_code": dock.error_code,
            "tank_level": dock.tank_level,
            "grey_water_level": dock.grey_water_level,
            "refill_state": dock.refill_state,
            "pad_wash_state": dock.pad_wash_state,
            "pad_dry_state": dock.pad_dry_state,
        },
    }
