"""Classic robot-local cleaning schedules."""

import json
from calendar import Day
from collections.abc import Iterable, Iterator, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta, timezone
from typing import Literal, NotRequired, Self, TypedDict

from .account import AccountRobot, ScheduleType
from .commands import (
    AreaTarget,
    AreaType,
    Cleaning,
    CommandName,
    CommandPayload,
    MissionCommand,
    PreparedCleaning,
    ScheduledCommand,
    ScheduleTiming,
    prepare_cleaning,
    read_command,
    selected_areas,
    team_command,
)
from .estimates import TimeEstimate, command_estimate_minutes
from .favorites import (
    DEFAULT_COMMAND_ID,
    Favorite,
    prepare_favorite,
)
from .maps import Room, SmartMap, Zone
from .preferences import CleaningPreferences


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledAreas:
    """Rooms and cleaning zones from one map, in the requested sequence."""

    smart_map: SmartMap = field(repr=False)
    targets: tuple[AreaTarget, ...]
    ordered: bool

    @classmethod
    def from_areas(
        cls, areas: Sequence[Room | Zone], *, ordered: bool = False
    ) -> Self:
        """Select rooms and zones from one map for a local schedule."""
        floor, targets = selected_areas(areas)
        return cls(smart_map=floor, targets=targets, ordered=ordered)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledCleaning:
    """A new robot-local cleaning. Omit areas for whole-home cleaning.

    A single-robot favorite supplies its saved targets and settings. If
    areas or preferences are also supplied, the complete cleaning must
    match the favorite. Daily schedules require quarter-hour start times.
    """

    days: frozenset[Day]
    local_time: time
    enabled: bool
    repeats_weekly: bool
    areas: ScheduledAreas | None = None
    preferences: CleaningPreferences | None = None
    favorite: Favorite | None = field(default=None, repr=False)

    @classmethod
    def weekly(
        cls,
        days: Iterable[Day],
        local_time: time,
        *,
        areas: Sequence[Room | Zone] | None = None,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
        favorite: Favorite | None = None,
        enabled: bool = True,
    ) -> Self:
        """Repeat at the robot's local time on the selected weekdays."""
        if ordered and areas is None:
            raise ValueError("Ordering requires an explicit area selection")
        return cls(
            days=frozenset(days),
            local_time=local_time,
            enabled=enabled,
            repeats_weekly=True,
            areas=None
            if areas is None
            else ScheduledAreas.from_areas(areas, ordered=ordered),
            preferences=preferences,
            favorite=favorite,
        )

    @property
    def source_favorite(self) -> Favorite | None:
        """The favorite supplying the command when no cleaning is specified."""
        if self.areas is None and self.preferences is None:
            return self.favorite
        return None

    def validate_daily(self) -> None:
        """Require a cleaning representable by a single weekday slot."""
        if self.favorite is not None:
            raise ValueError("Daily schedules cannot link favorites")
        if self.areas is not None:
            raise ValueError("Daily schedules cannot target areas")
        if self.preferences is not None:
            raise ValueError(
                "Daily schedules cannot store cleaning preferences"
            )
        if not self.repeats_weekly:
            raise ValueError("Daily schedules require weekly recurrence")
        _validate_daily_time(self.local_time)

    def __post_init__(self) -> None:
        validate_schedule_time(self.days, self.local_time)


def validate_schedule_time(days: frozenset[Day], local_time: time) -> None:
    if not days:
        raise ValueError("Choose at least one calendar day")
    validate_local_time(local_time)


def validate_local_time(local_time: time) -> None:
    if (
        local_time.tzinfo is not None
        or local_time.second
        or local_time.microsecond
    ):
        raise ValueError("Use a local time with minute precision")


@dataclass(frozen=True, slots=True)
class ScheduleEntry:
    """A robot-local start time and its configured days, independent of global holds."""

    days: frozenset[Day]
    local_time: time
    enabled: bool
    repeats_weekly: bool
    command_details: MissionCommand
    robot_id: str | None = field(default=None, repr=False, kw_only=True)

    @property
    def needs_area_names(self) -> bool:
        return self.command_details.needs_area_names(self.robot_id)

    def with_area_names(self, smart_maps: Iterable[SmartMap]) -> Self:
        """Resolve the command's targets against this robot's map revision."""
        command = self.command_details.with_area_names(
            smart_maps, robot_id=self.robot_id
        )
        if command is self.command_details:
            return self
        return replace(self, command_details=command)

    def estimated_minutes(
        self, estimates: Iterable[TimeEstimate]
    ) -> int | None:
        """Return the configured cleaning estimate independent of holds and enablement."""
        return command_estimate_minutes(
            self.command_details, self.robot_id, estimates
        )

    @property
    def team_id(self) -> str | None:
        """Identifier linking this start to a scheduled secondary action."""
        params = self.command_details.parameters
        return params.team_id if params is not None else None

    @property
    def command(self) -> CommandName:
        return self.command_details.name


@dataclass(frozen=True, slots=True)
class ScheduledStart:
    """Projected local start, including the robot's UTC offset.

    during_quiet_hours is None when unchecked or a matching one-time
    period has no date. An overlap does not predict robot behavior.
    """

    starts_at: datetime
    entry: ScheduleEntry
    during_quiet_hours: bool | None = None


def start_times(
    entry: ScheduleTiming,
    after: datetime,
    until: datetime | None,
    offsets: tuple[tuple[datetime, timezone], ...],
) -> Iterator[datetime]:
    """Match wall times within each reported constant-offset interval."""
    for index, (effective, zone) in enumerate(offsets):
        if until is not None and effective >= until:
            return
        end = offsets[index + 1][0] if index + 1 < len(offsets) else None
        if end is not None and end <= after:
            continue
        local = max(after, effective).astimezone(zone)
        first = datetime.combine(local.date(), entry.local_time, zone)
        if first <= after or first < effective:
            first += timedelta(days=1)
        while True:
            days = min((day - first.weekday()) % 7 for day in entry.days)
            candidate = first + timedelta(days=days)
            if end is not None and candidate >= end:
                break
            if until is not None and candidate >= until:
                return
            yield candidate
            if until is None or not entry.repeats_weekly:
                return
            first = candidate + timedelta(days=1)


class DailyScheduleFields(TypedDict):
    cycle: list[str]
    h: list[int]
    m: list[int]


class ScheduleStart(TypedDict):
    day: list[int]
    hour: int
    min: int


class ScheduleRow(TypedDict):
    enabled: bool
    type: int
    start: ScheduleStart
    cmd: NotRequired[CommandPayload]
    cmdStr: NotRequired[str]


_MAX_ENTRIES = 21
_DAYS = (
    Day.SUNDAY,
    Day.MONDAY,
    Day.TUESDAY,
    Day.WEDNESDAY,
    Day.THURSDAY,
    Day.FRIDAY,
    Day.SATURDAY,
)
_CYCLES = ("none", "clean", "quick", "start")


def _daily_entries(
    schedule: DailyScheduleFields, robot_id: str | None
) -> tuple[ScheduleEntry, ...]:
    entries: list[ScheduleEntry] = []
    for day, cycle, hour, minute in zip(
        _DAYS, schedule["cycle"], schedule["h"], schedule["m"], strict=True
    ):
        if cycle not in _CYCLES:
            raise ValueError("Unknown daily schedule cycle")
        entries.append(
            ScheduleEntry(
                frozenset({day}),
                time(min(23, max(0, hour)), min(59, max(0, minute))),
                cycle != "none",
                True,
                read_command({"command": cycle}),
                robot_id=robot_id,
            )
        )
    return tuple(entries)


def schedule_day_index(day: Day) -> int:
    return _DAYS.index(day)


def schedule_days(days: list[int]) -> frozenset[Day]:
    if any(type(day) is not int or not 0 <= day < len(_DAYS) for day in days):
        raise ValueError("Invalid schedule days")
    return frozenset(_DAYS[day] for day in days)


class ScheduleFields(TypedDict, total=False):
    cleanSchedule: DailyScheduleFields
    cleanSchedule2: list[ScheduleRow]


def _multiple_rows(reported: ScheduleFields) -> list[ScheduleRow]:
    if "cleanSchedule2" not in reported:
        raise ValueError("Missing multi-entry schedule")
    if "cleanSchedule" in reported:
        raise ValueError("Conflicting schedule formats")
    return reported["cleanSchedule2"]


def _schedule_commands(
    rows: list[ScheduleRow],
) -> Iterator[tuple[int, CommandPayload]]:
    for index, row in enumerate(rows):
        if "cmd" in row:
            if "cmdStr" not in row:
                yield index, row["cmd"]
        elif "cmdStr" in row:
            try:
                yield index, json.loads(row["cmdStr"].replace("'", '"'))
            except json.JSONDecodeError:
                continue


def _multiple_entries(
    rows: list[ScheduleRow],
    robot_id: str | None,
    smart_maps: tuple[SmartMap, ...] = (),
) -> Iterator[tuple[int, ScheduleEntry]]:
    for index, command in _schedule_commands(rows):
        row = rows[index]
        start = row["start"]
        frequency = row["type"]
        if frequency not in (0, 1):
            raise ValueError("Invalid schedule frequency")
        decoded: CommandPayload = {"command": "start", **command}
        if decoded.get("favorite_id") == "":
            del decoded["favorite_id"]
        if "pmap_id" in command and "regions" in command:
            decoded["regions"] = [
                region
                if region.get("type")
                else {"region_id": region["region_id"], "type": AreaType.ROOM}
                for region in command["regions"]
            ]
        details = read_command(
            decoded, robot_id=robot_id, smart_maps=smart_maps
        )
        entry = ScheduleEntry(
            days=schedule_days(start["day"]),
            local_time=time(start["hour"], start["min"]),
            enabled=row["enabled"],
            repeats_weekly=frequency == 0,
            command_details=details,
            robot_id=robot_id,
        )
        yield index, entry


def read_entries(
    reported: ScheduleFields,
    *,
    robot_id: str | None,
    smart_maps: Iterable[SmartMap] = (),
) -> tuple[ScheduleEntry, ...] | None:
    if "cleanSchedule2" in reported:
        entries = _multiple_entries(
            _multiple_rows(reported), robot_id, tuple(smart_maps)
        )
        return tuple(entry for _, entry in entries)
    if "cleanSchedule" in reported:
        return _daily_entries(reported["cleanSchedule"], robot_id)
    return None


def _encode_command(command: CommandPayload) -> str:
    # Firmware turns every apostrophe into a double quote before JSON parsing.
    encoded = json.dumps(command, sort_keys=True).replace("'", r"\u0027")
    return encoded.replace('"', "'")


def unlink_schedule(
    reported: ScheduleFields, kind: Literal["favorite", "team"], key: str
) -> tuple[ScheduleFields, int]:
    entries = _multiple_rows(reported)
    _check_capacity(len(entries))
    updated = entries.copy()
    count = 0
    for index, command in _schedule_commands(entries):
        if kind == "favorite":
            if command.get("favorite_id") != key:
                continue
            detached = command.copy()
            del detached["favorite_id"]
        else:
            params = command.get("params")
            if (
                params is None
                or "team" not in params
                or params["team"]["team_id"] != key
            ):
                continue
            detached = command.copy()
            remaining = detached.pop("params").copy()
            del remaining["team"]
            if remaining:
                detached["params"] = remaining
        changed = entries[index].copy()
        if "cmd" in changed:
            changed["cmd"] = detached
        else:
            changed["cmdStr"] = _encode_command(detached)
        updated[index] = changed
        count += 1
    return {"cleanSchedule2": updated}, count


def _matching_favorite_id(
    favorite: Favorite, robot: AccountRobot, requested: MissionCommand
) -> str:
    if favorite.smart_clean or len(favorite.commands) != 1:
        raise ValueError(
            "Expected a single-robot favorite without Smart Clean"
        )
    (saved,) = favorite.commands
    whole_home = requested.targets is None
    if (
        saved.robot_id != robot.robot_id
        or saved.command_id != DEFAULT_COMMAND_ID
        or saved.raw_name != requested.raw_name
        or saved.select_all is not whole_home
        or saved.parameters != requested.parameters
    ):
        raise ValueError("Scheduled cleaning does not match the favorite")
    # Android ignores map fields only when both commands select the whole home.
    if not whole_home and (
        saved.map_id != requested.map_id
        or saved.user_map_version_id != requested.user_map_version_id
        or saved.ordered != requested.ordered
        or saved.targets != requested.targets
        or saved.tag_ids != requested.tag_ids
    ):
        raise ValueError("Scheduled areas do not match the favorite")
    return favorite.favorite_id


def _check_capacity(count: int) -> None:
    if count > _MAX_ENTRIES:
        raise ValueError(
            f"Multiple schedules allow at most {_MAX_ENTRIES} entries"
        )


def _validate_daily_time(local_time: time) -> None:
    if local_time.minute % ScheduleType.ONCE_DAILY.interval_minutes:
        raise ValueError("Daily schedules require quarter-hour start times")


def _multiple_schedules(robot: AccountRobot) -> bool:
    multiple = robot.capabilities.supports_multiple_schedules
    if multiple is None:
        raise ValueError("Unknown robot schedule format")
    return multiple


def prepare_scheduled_cleaning(
    robot: AccountRobot,
    entry: ScheduledCleaning,
    *,
    smart_maps: Iterable[SmartMap] = (),
) -> PreparedCleaning:
    """Resolve one new schedule entry to its exact command payload.

    Validates schedule format, preferences and favorite links with the same
    rules used when replacing or appending the entry.
    """
    if not _multiple_schedules(robot):
        entry.validate_daily()
    if (favorite := entry.source_favorite) is not None:
        prepared = prepare_favorite(favorite, robot, smart_maps)
    elif entry.areas is None:
        prepared = prepare_cleaning(
            Cleaning.for_home(robot, preferences=entry.preferences)
        )
    else:
        prepared = prepare_cleaning(
            Cleaning(
                robot=robot,
                smart_map=entry.areas.smart_map,
                targets=entry.areas.targets,
                ordered=entry.areas.ordered,
                preferences=entry.preferences,
            )
        )
    command = prepared.command
    if robot.capabilities.supports_schedule_preferences is not True and (
        command.parameters is not None
        or any(
            target.parameters is not None for target in command.targets or ()
        )
    ):
        raise ValueError("Scheduled preferences are unsupported or unknown")
    if entry.favorite is not None:
        key = _matching_favorite_id(entry.favorite, robot, command)
        prepared = prepared.with_favorite(key)
    return replace(prepared, schedule=entry)


def _daily_schedule(
    entries: Iterable[ScheduledCommand],
    previous: DailyScheduleFields | None = None,
) -> DailyScheduleFields:
    daily: DailyScheduleFields
    if previous is None:
        daily = {"cycle": ["none"] * 7, "h": [0] * 7, "m": [0] * 7}
    else:
        daily = deepcopy(previous)
    assigned: set[Day] = set()
    for entry in entries:
        entry.validate_daily()
        for day in entry.days:
            index = schedule_day_index(day)
            if day in assigned:
                raise ValueError(
                    "Daily schedules allow only one entry per day"
                )
            if daily["cycle"][index] != "none":
                raise ValueError("A selected day already has a cleaning")
            assigned.add(day)
            daily["cycle"][index] = "start" if entry.enabled else "none"
            daily["h"][index] = entry.local_time.hour
            daily["m"][index] = entry.local_time.minute
    return daily


def schedule_update(
    robot: AccountRobot,
    entries: list[ScheduledCleaning] | tuple[ScheduledCleaning, ...],
    *,
    smart_maps: tuple[SmartMap, ...] = (),
) -> ScheduleFields:
    if not _multiple_schedules(robot):
        return {"cleanSchedule": _daily_schedule(entries)}

    _check_capacity(len(entries))
    rows: list[ScheduleRow] = []
    favorites: dict[Favorite, PreparedCleaning] = {}
    for entry in entries:
        source = entry.source_favorite
        if source is not None and source in favorites:
            prepared = favorites[source]
        else:
            prepared = prepare_scheduled_cleaning(
                robot, entry, smart_maps=smart_maps
            )
            if source is not None:
                favorites[source] = prepared
        rows.append(_multiple_entry(robot, entry, prepared.to_payload()))
    return {"cleanSchedule2": rows}


def schedule_start(days: frozenset[Day], local_time: time) -> ScheduleStart:
    return {
        "day": [index for index, day in enumerate(_DAYS) if day in days],
        "hour": local_time.hour,
        "min": local_time.minute,
    }


def _multiple_entry(
    robot: AccountRobot, entry: ScheduleTiming, command: CommandPayload
) -> ScheduleRow:
    row: ScheduleRow = {
        "enabled": entry.enabled,
        "type": 0 if entry.repeats_weekly else 1,
        "start": schedule_start(entry.days, entry.local_time),
    }
    if robot.schedule_type == ScheduleType.MULTIPLE:
        row["cmd"] = command
    else:
        row["cmdStr"] = _encode_command(command)
    return row


def append_cleaning(
    prepared: PreparedCleaning, reported: ScheduleFields
) -> ScheduleFields:
    """Keep existing wire entries intact when adding one cleaning."""
    entry = prepared.schedule
    if entry is None:
        raise ValueError("Expected a scheduled cleaning")
    if "cleanSchedule" in reported:
        daily = _daily_schedule((entry,), reported["cleanSchedule"])
        return {"cleanSchedule": daily}
    robot = prepared.robot
    rows = _multiple_rows(reported)
    _check_capacity(len(rows) + 1)
    if any(
        conflicts_with(entry, old)
        for _, old in _multiple_entries(rows, robot.robot_id)
    ):
        raise ValueError("New cleaning conflicts with an existing start")
    row = _multiple_entry(robot, entry, prepared.to_payload())
    return {"cleanSchedule2": [*rows, row]}


def edit_entry(
    reported: ScheduleFields,
    entry: ScheduleEntry,
    updated: ScheduleEntry | None,
) -> ScheduleFields | None:
    """Match the original start against the fresh report before editing it."""
    if "cleanSchedule" in reported:
        daily = reported["cleanSchedule"]
        entries = _daily_entries(daily, entry.robot_id)
        (day,) = entry.days
        index = schedule_day_index(day)
        if entries[index] != entry:
            raise ValueError("Scheduled cleaning changed or is ambiguous")
        if updated is None:
            updated = replace(entry, enabled=False)
        if not updated.repeats_weekly or updated.days != entry.days:
            raise ValueError(
                "Daily starts have a fixed weekday and repeat weekly"
            )
        if updated == entry:
            return None
        changed = daily.copy()
        if updated.enabled != entry.enabled:
            changed["cycle"] = daily["cycle"].copy()
            changed["cycle"][index] = "start" if updated.enabled else "none"
        if updated.local_time != entry.local_time:
            _validate_daily_time(updated.local_time)
            changed["h"] = daily["h"].copy()
            changed["m"] = daily["m"].copy()
            changed["h"][index] = updated.local_time.hour
            changed["m"][index] = updated.local_time.minute
        return {"cleanSchedule": changed}

    rows = _multiple_rows(reported).copy()
    existing = list(_multiple_entries(rows, entry.robot_id))
    matches = [i for i, current in existing if current == entry]
    if len(matches) != 1:
        raise ValueError("Scheduled cleaning changed or is ambiguous")
    (index,) = matches
    if updated is None:
        del rows[index]
    elif updated == entry:
        return None
    else:
        if any(
            conflicts_with(updated, old) for i, old in existing if i != index
        ):
            raise ValueError("New cleaning conflicts with an existing start")
        row = rows[index]
        start = schedule_start(updated.days, updated.local_time)
        if updated.days == entry.days:
            start["day"] = row["start"]["day"]
        rows[index] = {
            **row,
            "start": {**row["start"], **start},
            "enabled": updated.enabled,
            "type": 0 if updated.repeats_weekly else 1,
        }
    _check_capacity(len(rows))
    return {"cleanSchedule2": rows}


def append_team_schedule(
    robot: AccountRobot,
    reported: ScheduleFields,
    entry: ScheduledCleaning,
    team_ids: dict[Day, str],
) -> ScheduleFields:
    """Append one primary command per day without disabling existing cleanings."""
    rows = _multiple_rows(reported).copy()
    _check_capacity(len(rows) + len(team_ids))
    command = prepare_scheduled_cleaning(robot, entry).to_payload()
    for day, team_id in team_ids.items():
        single = replace(entry, days=frozenset({day}))
        rows.append(
            _multiple_entry(robot, single, team_command(command, team_id))
        )
    return {"cleanSchedule2": rows}


def conflicts_with(entry: ScheduleTiming, existing: ScheduleEntry) -> bool:
    if not existing.enabled or not entry.enabled:
        return False
    # The Classic editor checks a three-hour window across the week boundary.
    week = 7 * 24 * 60
    for day in entry.days:
        start = (
            day * 24 + entry.local_time.hour
        ) * 60 + entry.local_time.minute
        for other in existing.days:
            previous = (
                other * 24 + existing.local_time.hour
            ) * 60 + existing.local_time.minute
            distance = abs(previous - start)
            if min(distance, week - distance) < 180:
                return True
    return False
