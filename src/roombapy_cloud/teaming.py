"""Classic teaming configurations, live status and mission reports."""

from calendar import Day
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from secrets import choice
from typing import Literal, NotRequired, Required, Self, TypedDict

from ._mission import MissionReference
from .commands import (
    AreaType,
    CommandPayload,
    MissionCommand,
    area_details,
    read_command,
)
from .maps import SmartMap, matching_map
from .schedules import (
    ScheduledCleaning,
    ScheduleEntry,
    schedule_day_index,
    schedule_days,
)


class TeamingTime(StrEnum):
    """When the secondary action runs relative to the primary mission."""

    IN_MISSION = "in_mission"
    POST_MISSION = "post_mission"
    UNKNOWN = "unknown"


class TeamingType(StrEnum):
    ONE_TIME = "onetime"
    EVERY_TIME = "everytime"
    SCHEDULED = "scheduled"


@dataclass(frozen=True, slots=True)
class TeamingTrigger:
    """An area on the primary robot's map that triggers a secondary action."""

    kind: AreaType
    area_id: str = field(repr=False)
    map_id: str = field(repr=False)
    name: str | None = field(default=None, compare=False, repr=False)
    map_name: str | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class TeamingConfiguration:
    """One secondary action. A scheduled pair can have several actions.

    Classic defaults recurring actions to IN_MISSION when timing is omitted.
    raw_timing retains the reported value, including unknown spellings.
    """

    primary_robot_id: str = field(repr=False)
    secondary_robot_id: str = field(repr=False)
    kind: TeamingType
    team_id: str | None = field(repr=False)
    secondary_command: MissionCommand
    cancelled: bool | None
    enabled: bool | None
    timing: TeamingTime | None
    raw_timing: str | None = field(repr=False)
    ignore_primary_failure: bool | None
    days: frozenset[Day] | None
    local_time: time | None
    triggers: tuple[TeamingTrigger, ...] | None = None

    def with_area_names(self, smart_maps: Iterable[SmartMap]) -> Self:
        """Resolve primary triggers and secondary targets on their own maps."""
        maps = tuple(smart_maps)
        command = self.secondary_command.with_area_names(
            maps, robot_id=self.secondary_robot_id
        )
        if not self.triggers:
            return (
                self
                if command is self.secondary_command
                else replace(self, secondary_command=command)
            )
        floors = {
            key: matching_map(maps, robot_id=self.primary_robot_id, map_id=key)
            for key in {t.map_id for t in self.triggers}
        }
        triggers: list[TeamingTrigger] = []
        for trigger in self.triggers:
            floor = floors[trigger.map_id]
            details = area_details(floor, trigger.kind, trigger.area_id)
            triggers.append(
                replace(
                    trigger,
                    name=details["name"],
                    map_name=None if floor is None else floor.name,
                )
            )
        return replace(
            self, triggers=tuple(triggers), secondary_command=command
        )

    def linked_from(self, entry: ScheduleEntry) -> bool:
        """Whether the primary robot's start requests this scheduled action."""
        return (
            self.kind is TeamingType.SCHEDULED
            and entry.robot_id == self.primary_robot_id
            and self.team_id is not None
            and entry.team_id == self.team_id
        )


class _RoomTrigger(TypedDict):
    type: Literal["rid"]
    pmap_id: str
    rid: str


class _ZoneTrigger(TypedDict):
    type: Literal["zid"]
    pmap_id: str
    zid: str


type _Trigger = _RoomTrigger | _ZoneTrigger


def _triggers(records: list[_Trigger]) -> tuple[TeamingTrigger, ...]:
    triggers: list[TeamingTrigger] = []
    for row in records:
        kind = AreaType(row["type"])
        area = row["rid"] if row["type"] == "rid" else row["zid"]
        map_id = row["pmap_id"]
        if not area or not map_id:
            raise ValueError(
                "Expected a map and area ID for each teaming trigger"
            )
        triggers.append(TeamingTrigger(kind, area, map_id))
    return tuple(triggers)


# Classic 7.18 uses this alphabet, including the repeated x and X.
_TEAM_ALPHABET = (
    "1234567890abcdefghijklmnopqrxtuvwxyzABCDEFGHIJKLMNOPQRXTUVWXYZ-_+=,./?"
)


def new_team_id(existing: set[str | None]) -> str:
    while True:
        candidate = "".join(choice(_TEAM_ALPHABET) for _ in range(8))
        if candidate not in existing:
            return candidate


class _Start(TypedDict):
    day: list[int]
    hour: int
    minute: int


class TeamAction(TypedDict):
    cmd: CommandPayload
    team_id: NotRequired[str]
    cancelled: NotRequired[bool]
    ignore_primary_failure: NotRequired[bool]
    teaming_time: NotRequired[str]
    start: NotRequired[_Start]
    triggers: NotRequired[list[_Trigger]]


class TeamSchedule(TypedDict):
    schedule: list[TeamAction]


class TeamConfigurationRecord(TypedDict, total=False):
    teaming_type: Required[str]
    primary_robot_id: str
    secondary_robot_id: str
    teaming_enable: str
    scheduled_data: TeamSchedule
    onetime_data: TeamAction
    everytime_data: TeamAction


class _Teams(TypedDict, total=False):
    primary: list[TeamConfigurationRecord]
    secondary: list[TeamConfigurationRecord]


class TeamConfigurationResponse(TypedDict):
    teaming: _Teams


def parse_teaming_configurations(
    response: TeamConfigurationResponse, *, robot_id: str
) -> list[TeamingConfiguration]:
    """Resolve the queried robot's role and retain every action in gateway order."""
    return [action for action, _ in _read_actions(response, robot_id)]


def _read_actions(
    response: TeamConfigurationResponse, robot_id: str
) -> Iterator[tuple[TeamingConfiguration, TeamAction]]:
    teams = response["teaming"]
    for pair in teams.get("primary", []):
        if "secondary_robot_id" not in pair:
            raise ValueError("Missing secondary robot ID")
        yield from _pair_actions(pair, robot_id, pair["secondary_robot_id"])
    for pair in teams.get("secondary", []):
        if "primary_robot_id" not in pair:
            raise ValueError("Missing primary robot ID")
        yield from _pair_actions(pair, pair["primary_robot_id"], robot_id)


def _pair_actions(
    pair: TeamConfigurationRecord, primary: str, secondary: str
) -> Iterator[tuple[TeamingConfiguration, TeamAction]]:
    if not primary or not secondary:
        raise ValueError("Missing teaming robot ID")
    kind = TeamingType(pair["teaming_type"])
    enabled = None
    if kind is TeamingType.SCHEDULED:
        if "scheduled_data" not in pair:
            raise ValueError("Missing team schedule")
        actions = pair["scheduled_data"]["schedule"]
    else:
        if kind is TeamingType.ONE_TIME and "onetime_data" in pair:
            action = pair["onetime_data"]
        elif kind is TeamingType.EVERY_TIME and "everytime_data" in pair:
            action = pair["everytime_data"]
        else:
            raise ValueError("Missing teaming action")
        actions = [action]
        if kind is TeamingType.EVERY_TIME and "teaming_enable" in pair:
            if pair["teaming_enable"] not in ("true", "false"):
                raise ValueError("Invalid teaming enable flag")
            enabled = pair["teaming_enable"] == "true"

    for action in actions:
        team_id = action.get("team_id")
        if team_id is None and kind is not TeamingType.EVERY_TIME:
            raise ValueError("Missing team ID")
        if team_id == "":
            raise ValueError("Invalid team ID")
        for key, value in action.items():
            if (
                key in ("cancelled", "ignore_primary_failure")
                and type(value) is not bool
            ):
                raise TypeError("Expected a boolean teaming flag")
        start = action.get("start")
        raw_timing = action.get("teaming_time")
        if raw_timing is None:
            timing = (
                TeamingTime.IN_MISSION
                if kind is TeamingType.EVERY_TIME
                else None
            )
        else:
            timing = (
                TeamingTime(raw_timing)
                if raw_timing in TeamingTime
                else TeamingTime.UNKNOWN
            )
        yield (
            TeamingConfiguration(
                primary_robot_id=primary,
                secondary_robot_id=secondary,
                kind=kind,
                team_id=team_id,
                secondary_command=read_command(action["cmd"]),
                cancelled=action.get("cancelled"),
                enabled=enabled,
                timing=timing,
                raw_timing=raw_timing,
                triggers=_triggers(action["triggers"])
                if "triggers" in action
                else None,
                ignore_primary_failure=action.get("ignore_primary_failure"),
                days=None if start is None else schedule_days(start["day"]),
                local_time=None
                if start is None
                else time(start["hour"], start["minute"]),
            ),
            action,
        )


def existing_team_schedule(
    response: TeamConfigurationResponse,
    primary: str,
    secondary: str,
    *,
    remove: TeamingConfiguration | None = None,
    reserved: set[str | None] | None = None,
) -> TeamSchedule | None:
    """Collect scheduled actions for a single pair from a fresh gateway response."""
    found = False
    retained: list[tuple[TeamingConfiguration, TeamAction]] = []
    for action, row in _read_actions(response, primary):
        if reserved is not None:
            reserved.add(action.team_id)
        if (
            action.kind is not TeamingType.SCHEDULED
            or action.primary_robot_id != primary
            or action.secondary_robot_id != secondary
        ):
            continue
        if remove is not None and action.team_id == remove.team_id:
            if found or action != remove:
                raise ValueError(
                    "Scheduled teaming action changed or is ambiguous"
                )
            found = True
            continue
        retained.append((action, row))
    if remove is not None and not found:
        return None

    remaining: list[TeamAction] = []
    for action, row in retained:
        # Android re-emits only the scheduled command, ID, failure policy and start.
        if action.cancelled or action.triggers or action.timing is not None:
            raise ValueError("Cannot preserve remaining team action settings")
        if (
            action.ignore_primary_failure is None
            or action.team_id is None
            or "start" not in row
        ):
            raise ValueError("Incomplete remaining team action")
        remaining.append(
            {
                "team_id": action.team_id,
                "cmd": row["cmd"],
                "ignore_primary_failure": action.ignore_primary_failure,
                "start": row["start"],
            }
        )
    return {"schedule": remaining}


def confirm_team_action(
    actions: list[TeamingConfiguration],
    primary: str,
    secondary: str,
    kind: TeamingType,
    requested: TeamAction,
) -> TeamingConfiguration:
    if "team_id" not in requested or "ignore_primary_failure" not in requested:
        raise ValueError("Incomplete requested teaming action")
    matches = [
        action
        for action in actions
        if action.kind is kind
        and action.team_id == requested["team_id"]
        and action.primary_robot_id == primary
        and action.secondary_robot_id == secondary
    ]
    if len(matches) != 1:
        raise ValueError("Gateway did not confirm a unique teaming action")
    (action,) = matches
    if (
        action.cancelled
        or action.ignore_primary_failure
        is not requested["ignore_primary_failure"]
        or action.secondary_command != read_command(requested["cmd"])
    ):
        raise ValueError("Gateway did not confirm the requested cleaning")
    if "start" in requested:
        start = requested["start"]
        if action.days != schedule_days(
            start["day"]
        ) or action.local_time != time(start["hour"], start["minute"]):
            raise ValueError("Gateway did not confirm the scheduled time")
    return action


def add_team_actions(
    schedule: TeamSchedule,
    entry: ScheduledCleaning,
    command: CommandPayload,
    ignore_primary_failure: bool,
    used: set[str | None],
) -> dict[Day, str]:
    for row in schedule["schedule"]:
        if "start" not in row:
            raise ValueError("Missing start time for scheduled team action")
        start = row["start"]
        if (start["hour"], start["minute"]) == (
            entry.local_time.hour,
            entry.local_time.minute,
        ) and entry.days.intersection(schedule_days(start["day"])):
            raise ValueError("A secondary action already exists at this time")
    ids: dict[Day, str] = {}
    for day in sorted(entry.days, key=schedule_day_index):
        key = new_team_id(used)
        used.add(key)
        ids[day] = key
        schedule["schedule"].append(
            {
                "team_id": key,
                "cmd": command,
                "ignore_primary_failure": ignore_primary_failure,
                "start": {
                    "day": [schedule_day_index(day)],
                    "hour": entry.local_time.hour,
                    "minute": entry.local_time.minute,
                },
            }
        )
    return ids


class TeamingStatus(StrEnum):
    UNKNOWN = "unknown"
    SUCCESS = "Success"
    IN_PROGRESS = "InProgress"
    CANCELLED = "Cancelled"
    FAILURE = "Failure"


class TeamingDetail(StrEnum):
    UNKNOWN = "unknown"
    PRIMARY_FAILED = "PrimaryFailed"
    PRIMARY_STARTING = "PrimaryStarting"
    PRIMARY_RUNNING = "PrimaryRunning"
    SECONDARY_STARTING = "SecondaryStarting"
    SECONDARY_RUNNING = "SecondaryRunning"
    PRIMARY_USER_CANCELLED = "PrimaryUserCancelled"
    SECONDARY_USER_CANCELLED = "SecondaryUserCancelled"
    TEAMING_CANCELLED = "TeamingCancelled"
    PRIMARY_ROBOT_CANCELLED = "PrimaryRobotCancelled"
    SECONDARY_ROBOT_CANCELLED = "SecondaryRobotCancelled"
    SECONDARY_ALREADY_RUNNING = "SecondaryAlreadyRunning"
    PRIMARY_ERROR = "PrimaryError"
    SECONDARY_ERROR = "SecondaryError"
    SECONDARY_NOT_READY = "SecondaryNotReady"
    SECONDARY_NO_COMMS = "SecondaryNoComms"


def _teaming_status(
    state: str,
) -> tuple[TeamingStatus, tuple[TeamingDetail, ...]]:
    if not state:
        raise ValueError("Missing teaming state")
    status, *details = state.split(":")
    if not status or len(details) > 2 or not all(details):
        raise ValueError("Invalid teaming state")
    return (
        TeamingStatus(status)
        if status in TeamingStatus
        else TeamingStatus.UNKNOWN,
        tuple(
            TeamingDetail(detail)
            if detail in TeamingDetail
            else TeamingDetail.UNKNOWN
            for detail in details
        ),
    )


@dataclass(frozen=True, slots=True)
class TeamingState:
    """A robot's latest reported team event, even when it has expired."""

    team_id: str | None = field(repr=False)
    reported_at: datetime | None
    status: TeamingStatus | None
    raw_state: str | None = field(repr=False)
    details: tuple[TeamingDetail, ...]

    def in_progress_at(self, instant: datetime) -> bool | None:
        """Apply Classic's five-hour freshness check at whole-second precision."""
        if instant.utcoffset() is None:
            raise ValueError("Expected a timezone-aware instant")
        if self.status is None or self.status is TeamingStatus.UNKNOWN:
            return None
        if self.status is not TeamingStatus.IN_PROGRESS:
            return False
        if self.reported_at is None:
            return None
        now = instant.astimezone(UTC).replace(microsecond=0)
        return now - self.reported_at <= timedelta(hours=5)


class TeamingFields(TypedDict, total=False):
    teamId: str
    state: str
    ts: int


def read_teaming_state(raw: TeamingFields | None) -> TeamingState | None:
    if raw is None:
        return None
    team_id = raw.get("teamId")
    timestamp = raw.get("ts")
    if timestamp is not None and type(timestamp) is not int:
        raise TypeError("Expected an integer teaming timestamp")
    state = raw.get("state")
    status, details = (None, ()) if state is None else _teaming_status(state)
    return TeamingState(
        team_id=team_id,
        reported_at=None
        if timestamp is None
        else datetime.fromtimestamp(timestamp, UTC),
        status=status,
        raw_state=state,
        details=details,
    )


@dataclass(frozen=True, slots=True)
class TeamingMission:
    """A mission number scoped to the robot that ran it."""

    robot_id: str = field(repr=False)
    number: int

    def matches[T: MissionReference](
        self, history: Iterable[T]
    ) -> tuple[T, ...]:
        """Return all matching records in input order, including duplicates."""
        return tuple(
            mission
            for mission in history
            if mission.robot_id == self.robot_id
            and mission.number == self.number
        )


@dataclass(frozen=True, slots=True)
class TeamingReport:
    """One team run. A secondary mission may not have started."""

    team_id: str = field(repr=False)
    primary: TeamingMission
    secondary_robot_id: str | None = field(repr=False)
    secondary_number: int | None
    status: TeamingStatus
    raw_state: str = field(repr=False)
    details: tuple[TeamingDetail, ...]

    @property
    def secondary(self) -> TeamingMission | None:
        """The mop can be identified even when it has no mission number."""
        if self.secondary_robot_id is None or self.secondary_number is None:
            return None
        return TeamingMission(self.secondary_robot_id, self.secondary_number)


def teaming_reports_by_mission(
    reports: Iterable[TeamingReport], robot_id: str | None
) -> dict[int, tuple[TeamingReport, ...]]:
    """Index either role for one robot, preserving the order of its reports."""
    if not robot_id:
        raise ValueError("A robot ID is required to match teaming reports")
    groups: dict[int, list[TeamingReport]] = {}
    for report in reports:
        for reference in {report.primary, report.secondary}:
            if reference is not None and reference.robot_id == robot_id:
                groups.setdefault(reference.number, []).append(report)
    return {number: tuple(items) for number, items in groups.items()}


class TeamMissionRecord(TypedDict):
    team_id: str
    teaming_state: str
    primary_robot_id: str
    primary_nMssn: int
    secondary_robot_id: NotRequired[str]
    secondary_nMssn: NotRequired[int]


class TeamMissionResponse(TypedDict):
    report: list[TeamMissionRecord]


def _mission_fields(
    robot_id: str | None, number: int | None
) -> tuple[str | None, int | None]:
    if number is not None and type(number) is not int:
        raise TypeError("Expected an integer mission number")
    if not robot_id:
        return None, None
    return robot_id, None if number == -1 else number


def parse_teaming_reports(
    response: TeamMissionResponse,
) -> list[TeamingReport]:
    """Read team runs in gateway order, preserving unknown status and detail codes."""
    rows = response["report"]
    reports: list[TeamingReport] = []
    for row in rows:
        team_id = row["team_id"]
        if not team_id:
            raise ValueError("Missing team ID")
        primary_id, primary_number = _mission_fields(
            row["primary_robot_id"], row["primary_nMssn"]
        )
        if primary_id is None or primary_number is None:
            raise ValueError("Missing primary mission")
        secondary_id, secondary_number = _mission_fields(
            row.get("secondary_robot_id"), row.get("secondary_nMssn")
        )
        state = row["teaming_state"]
        status, details = _teaming_status(state)
        reports.append(
            TeamingReport(
                team_id=team_id,
                primary=TeamingMission(primary_id, primary_number),
                secondary_robot_id=secondary_id,
                secondary_number=secondary_number,
                status=status,
                raw_state=state,
                details=details,
            )
        )
    return reports
