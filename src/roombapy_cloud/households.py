"""Classic account households and cloud schedules."""

from calendar import Day
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from types import MappingProxyType
from typing import NotRequired, TypedDict

from .commands import CommandParameters, read_parameters
from .favorites import Favorite, saved_favorite_id
from .schedules import (
    ScheduleStart,
    schedule_days,
    schedule_start,
    validate_local_time,
    validate_schedule_time,
)
from .shadows import CurrentState


@dataclass(frozen=True, slots=True)
class Household:
    """Household robots in service order.

    robot_record_created_at maps robot IDs to the creation time of their
    entry in this household, when reported. It does not date registration.
    """

    household_id: str
    name: str
    robot_ids: tuple[str, ...]
    robot_record_created_at: Mapping[str, datetime] = field(hash=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class _HouseholdSchedule:
    household_id: str
    household_schedule_id: str
    schedule_id: str
    robot_id: str
    name: str | None
    days: frozenset[Day]
    local_time: time
    enabled: bool
    repeats_weekly: bool
    schedule_ids_by_robot: Mapping[str, str] | None = field(
        default=None, hash=False
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class DoNotDisturbSchedule(_HouseholdSchedule):
    """One robot's quiet period. Writes affect the entire household group."""

    name: str
    end_time: time

    def active_for(
        self, state: CurrentState, *, at: datetime | None = None
    ) -> bool | None:
        """Evaluate at the snapshot or an aware instant. Unknown robot time yields None."""
        if self.robot_id != state.robot_id:
            raise ValueError(
                "Quiet period and current state must belong to the same robot"
            )
        if not self.enabled:
            return False
        local = state.local_time if at is None else state.local_time_at(at)
        return None if local is None else self.active_at(local)

    def active_at(self, robot_local: datetime) -> bool:
        """Check the enabled window at the robot's local weekday and time.

        A one-time assignment has no calendar date. Use a current schedule
        snapshot for that check. The start is inclusive and the end exclusive.
        """
        if not self.enabled:
            return False
        day = Day(robot_local.weekday())
        clock = robot_local.time()
        if self.local_time < self.end_time:
            return (
                day in self.days and self.local_time <= clock < self.end_time
            )
        previous = Day((day - 1) % 7)
        return (day in self.days and clock >= self.local_time) or (
            previous in self.days and clock < self.end_time
        )


def during_quiet_hours(
    periods: Iterable[DoNotDisturbSchedule], robot_id: str, local: datetime
) -> bool | None:
    """Check the projected start against this robot's household assignments."""
    uncertain = False
    for period in periods:
        if period.robot_id != robot_id or not period.active_at(local):
            continue
        if period.repeats_weekly:
            return True
        uncertain = True
    return None if uncertain else False


@dataclass(frozen=True, slots=True, kw_only=True)
class SmartCleanSchedule(_HouseholdSchedule):
    """One robot assignment. Updates and deletion apply to the entire group.

    schedule_ids_by_robot is absent for groups with mixed actions.
    """

    favorite_id: str
    timebox_minutes: int | None
    favorite: Favorite | None = field(compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledDoNotDisturb:
    """A household quiet period. An earlier end time means the following day."""

    name: str
    days: frozenset[Day]
    local_time: time
    end_time: time
    enabled: bool
    repeats_weekly: bool

    def __post_init__(self) -> None:
        validate_schedule_time(self.days, self.local_time)
        validate_local_time(self.end_time)
        _validate_quiet_period(self.name, self.local_time, self.end_time)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledSmartClean:
    """A household-local schedule for one saved Smart Clean favorite."""

    favorite: Favorite
    days: frozenset[Day]
    local_time: time
    enabled: bool
    repeats_weekly: bool
    name: str | None = None
    timebox_minutes: int | None = None

    def __post_init__(self) -> None:
        validate_schedule_time(self.days, self.local_time)
        if self.timebox_minutes is not None and self.timebox_minutes not in (
            15,
            30,
            45,
        ):
            raise ValueError(
                "Choose a 15, 30 or 45 minute Smart Clean timebox"
            )


class HouseholdAsset(TypedDict):
    robot_id: str
    creation_timestamp: NotRequired[int]


class HouseholdRecord(TypedDict):
    household_id: str
    household_name: str
    household_robots: list[HouseholdAsset]


class _CommandName(TypedDict):
    command: str


class HouseholdScheduleAction(TypedDict, total=False):
    command: _CommandName
    favorite_id: str
    params: CommandParameters


class HouseholdScheduleOptions(TypedDict):
    robot_id: str
    name: NotRequired[str]
    frequency: str
    start: ScheduleStart
    enabled: bool
    commands: list[HouseholdScheduleAction]
    end_commands: NotRequired[list[HouseholdScheduleAction]]
    end: NotRequired[ScheduleStart]


class HouseholdScheduleAssignment(TypedDict):
    schedule_id: str
    options: HouseholdScheduleOptions


class HouseholdScheduleGroup(TypedDict):
    household_schedule_id: str
    schedules: list[HouseholdScheduleAssignment]


class HouseholdScheduleReport(TypedDict):
    household_schedules: list[HouseholdScheduleGroup]


def _identifier(value: str) -> str:
    if not value:
        raise ValueError("Expected a nonempty household, schedule or robot ID")
    return value


def parse_households(records: list[HouseholdRecord]) -> list[Household]:
    """Read households without selecting a default household or robot."""
    result: list[Household] = []
    for row in records:
        robots = row["household_robots"]
        result.append(
            Household(
                _identifier(row["household_id"]),
                row["household_name"],
                tuple(_identifier(robot["robot_id"]) for robot in robots),
                MappingProxyType(
                    {
                        robot["robot_id"]: datetime.fromtimestamp(
                            robot["creation_timestamp"], UTC
                        )
                        for robot in robots
                        if "creation_timestamp" in robot
                    }
                ),
            )
        )
    return result


def _schedule_ids(
    assignments: list[HouseholdScheduleAssignment],
) -> Mapping[str, str]:
    ids: dict[str, str] = {}
    for assignment in assignments:
        robot_id = _identifier(assignment["options"]["robot_id"])
        if robot_id in ids:
            raise ValueError("Duplicate robot in household schedule")
        ids[robot_id] = _identifier(assignment["schedule_id"])
    return MappingProxyType(ids)


_WEEKLY = {"ONCE": False, "WEEKLY": True}


def _groups(
    report: HouseholdScheduleReport, household_id: str
) -> Iterator[tuple[str, list[HouseholdScheduleAssignment], bool]]:
    _identifier(household_id)
    groups = report["household_schedules"]
    for group in groups:
        assignments = group["schedules"]
        supported = [
            a for a in assignments if a["options"]["frequency"] in _WEEKLY
        ]
        yield (
            _identifier(group["household_schedule_id"]),
            supported,
            len(supported) == len(assignments),
        )


def _week_time(value: ScheduleStart) -> tuple[frozenset[Day], time]:
    days = schedule_days(value["day"])
    if not days or len(days) != len(value["day"]):
        raise ValueError("Expected distinct household schedule days")
    if type(value["hour"]) is not int or type(value["min"]) is not int:
        raise TypeError("Expected an integer hour and minute")
    return days, time(value["hour"], value["min"])


def _timing(
    options: HouseholdScheduleOptions,
) -> tuple[frozenset[Day], time, bool]:
    if type(options["enabled"]) is not bool:
        raise TypeError("Expected a boolean schedule switch")
    days, start = _week_time(options["start"])
    return days, start, _WEEKLY[options["frequency"]]


_DND_START = ("start_dnd", "pause", "dock")
_DND_END = ("stop_dnd",)


def _validate_quiet_period(name: str | None, start: time, end: time) -> None:
    if not isinstance(name, str) or not name:
        raise ValueError("Expected a nonempty Do Not Disturb name")
    if end == start:
        raise ValueError("Do Not Disturb start and end must differ")


def _quiet_end(start: ScheduleStart, end: time) -> ScheduleStart:
    # Android pairs each end day by index, even when wrapping from Saturday to Sunday.
    overnight = (end.hour, end.minute) < (start["hour"], start["min"])
    return {
        "day": [(day + int(overnight)) % 7 for day in start["day"]],
        "hour": end.hour,
        "min": end.minute,
    }


def _command_names(
    commands: list[HouseholdScheduleAction],
) -> tuple[str | None, ...]:
    names: list[str | None] = []
    for action in commands:
        command = action.get("command")
        names.append(command["command"] if isinstance(command, dict) else None)
    return tuple(names)


def parse_do_not_disturb_schedules(
    report: HouseholdScheduleReport, *, household_id: str
) -> list[DoNotDisturbSchedule]:
    """Read quiet periods per robot, preserving household and assignment IDs."""
    result: list[DoNotDisturbSchedule] = []
    for group_id, assignments, complete in _groups(report, household_id):
        periods = [
            item
            for item in assignments
            if _command_names(item["options"]["commands"]) == _DND_START
        ]
        if not periods:
            continue
        ids = (
            _schedule_ids(assignments)
            if complete and len(periods) == len(assignments)
            else None
        )
        for assignment in periods:
            options = assignment["options"]
            if (
                "end_commands" not in options
                or _command_names(options["end_commands"]) != _DND_END
            ):
                raise ValueError("Expected a Do Not Disturb stop command")
            days, start, weekly = _timing(options)
            if "end" not in options or "name" not in options:
                raise ValueError("Expected a Do Not Disturb name and end time")
            _, end = _week_time(options["end"])
            _validate_quiet_period(options["name"], start, end)
            if (
                options["end"]["day"]
                != _quiet_end(options["start"], end)["day"]
            ):
                raise ValueError("Incompatible Do Not Disturb start and end")
            result.append(
                DoNotDisturbSchedule(
                    household_id=household_id,
                    household_schedule_id=group_id,
                    schedule_id=_identifier(assignment["schedule_id"]),
                    robot_id=_identifier(options["robot_id"]),
                    schedule_ids_by_robot=ids,
                    name=options["name"],
                    days=days,
                    local_time=start,
                    end_time=end,
                    enabled=options["enabled"],
                    repeats_weekly=weekly,
                )
            )
    return result


def _favorite_action(
    options: HouseholdScheduleOptions,
) -> tuple[str, CommandParameters | None] | None:
    commands = options["commands"]
    if len(commands) != 1 or "favorite_id" not in commands[0]:
        return None
    return saved_favorite_id(commands[0]["favorite_id"]), commands[0].get(
        "params"
    )


def parse_smart_clean_schedules(
    report: HouseholdScheduleReport,
    *,
    household_id: str,
    favorites: Iterable[Favorite] = (),
) -> list[SmartCleanSchedule]:
    """Read single-favorite household actions and retain unresolved favorite IDs."""
    by_id: dict[str, Favorite] = {}
    for favorite in favorites:
        if favorite.favorite_id in by_id:
            raise ValueError("Duplicate favorite ID")
        by_id[favorite.favorite_id] = favorite

    result: list[SmartCleanSchedule] = []
    for group_id, assignments, complete in _groups(report, household_id):
        actions = [_favorite_action(item["options"]) for item in assignments]
        if not any(actions):
            continue
        keys = {action[0] for action in actions if action is not None}
        ids = (
            _schedule_ids(assignments)
            if complete and None not in actions and len(keys) == 1
            else None
        )
        for assignment, command in zip(assignments, actions, strict=True):
            if command is None:
                continue
            options = assignment["options"]
            key, raw_params = command
            params = read_parameters(raw_params)
            days, start, weekly = _timing(options)
            result.append(
                SmartCleanSchedule(
                    household_id=household_id,
                    household_schedule_id=group_id,
                    schedule_id=assignment["schedule_id"],
                    robot_id=options["robot_id"],
                    schedule_ids_by_robot=ids,
                    favorite_id=key,
                    favorite=by_id.get(key),
                    name=options.get("name"),
                    days=days,
                    local_time=start,
                    enabled=options["enabled"],
                    repeats_weekly=weekly,
                    timebox_minutes=None
                    if params is None
                    else params.timebox_minutes,
                )
            )
    return result


class _AssignmentWrite(TypedDict):
    options: HouseholdScheduleOptions
    schedule_id: NotRequired[str]


class _GroupWrite(TypedDict):
    schedules: list[_AssignmentWrite]


def _smart_clean_action(
    household: Household, entry: ScheduledSmartClean
) -> HouseholdScheduleAction:
    favorite = entry.favorite
    if (
        not favorite.smart_clean
        or not favorite.cloud_capable
        or len(favorite.commands) != 1
    ):
        raise ValueError("Expected a single-robot Smart Clean favorite")
    (saved,) = favorite.commands
    if saved.name != "start":
        raise ValueError("Expected a Smart Clean start command")
    data = favorite.smart_clean_data
    if data is not None and (
        data.robot_id != saved.robot_id
        or data.smart_clean_id != saved.smart_clean_id
    ):
        raise ValueError("Conflicting Smart Clean recommendation")
    if saved.robot_id not in household.robot_ids:
        raise ValueError("Favorite robot is outside this household")
    action: HouseholdScheduleAction = {"favorite_id": favorite.favorite_id}
    if entry.timebox_minutes is not None:
        action["params"] = {"timebox": entry.timebox_minutes}
    return action


def household_schedule_payload(
    household: Household,
    entry: ScheduledSmartClean | ScheduledDoNotDisturb,
    *,
    schedule_ids: Mapping[str, str] | None = None,
) -> _GroupWrite:
    robots = household.robot_ids
    if not robots or len(set(robots)) != len(robots):
        raise ValueError("Expected distinct household robots")
    start = schedule_start(entry.days, entry.local_time)
    commands: list[HouseholdScheduleAction]
    if isinstance(entry, ScheduledDoNotDisturb):
        commands = [{"command": {"command": name}} for name in _DND_START]
    else:
        commands = [_smart_clean_action(household, entry)]
    assignments: list[_AssignmentWrite] = []
    for robot_id in robots:
        options: HouseholdScheduleOptions = {
            "robot_id": _identifier(robot_id),
            "enabled": entry.enabled,
            "frequency": "WEEKLY" if entry.repeats_weekly else "ONCE",
            "start": start,
            "commands": commands,
        }
        if isinstance(entry, ScheduledDoNotDisturb):
            options["end"] = _quiet_end(start, entry.end_time)
            options["end_commands"] = [
                {"command": {"command": name}} for name in _DND_END
            ]
        if entry.name:
            options["name"] = entry.name
        assignment: _AssignmentWrite = {"options": options}
        if schedule_ids is not None:
            assignment["schedule_id"] = _identifier(schedule_ids[robot_id])
        assignments.append(assignment)
    return {"schedules": assignments}


def created_schedule_id(
    group: HouseholdScheduleGroup, household: Household
) -> str:
    """Check the server-assigned group and per-robot IDs before reporting success."""
    key = _identifier(group["household_schedule_id"])
    if set(_schedule_ids(group["schedules"])) != set(household.robot_ids):
        raise ValueError(
            "Gateway did not confirm all household schedule assignments"
        )
    return key


def existing_schedule_ids(
    household: Household, schedule: _HouseholdSchedule
) -> Mapping[str, str]:
    """Require one assignment for every current member before a group write."""
    if schedule.household_id != household.household_id:
        raise ValueError("Schedule belongs to another household")
    ids = schedule.schedule_ids_by_robot
    if (
        not ids
        or len(ids) != len(household.robot_ids)
        or set(ids) != set(household.robot_ids)
        or ids.get(schedule.robot_id) != schedule.schedule_id
    ):
        raise ValueError("Expected a complete household schedule group")
    return ids
