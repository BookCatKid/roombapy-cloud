"""Combined robot and household schedule projections."""

from dataclasses import dataclass, field
from datetime import datetime

from .account import AccountRobot
from .households import (
    DoNotDisturbSchedule,
    SmartCleanSchedule,
    during_quiet_hours,
)
from .schedules import ScheduleEntry, start_times
from .shadows import CurrentState
from .teaming import TeamingConfiguration


@dataclass(frozen=True, slots=True)
class HouseholdStart:
    """One weekly match. Team follow-ups have no independent start time."""

    robot: AccountRobot
    starts_at: datetime
    entry: ScheduleEntry | SmartCleanSchedule
    follow_ups: tuple[TeamingConfiguration, ...]
    during_quiet_hours: bool | None
    simultaneous: bool


@dataclass(frozen=True, slots=True)
class HouseholdPlan:
    """Projected starts and undated one-time assignments for one household.

    Simultaneous means two starts on the same robot at the same instant.
    Neither a collision nor a quiet period predicts how the robot will act.
    """

    starts: tuple[HouseholdStart, ...]
    undated: tuple[ScheduleEntry | SmartCleanSchedule, ...]
    quiet_hours: tuple[DoNotDisturbSchedule, ...]
    unavailable_robot_ids: tuple[str, ...] = field(repr=False)


def robot_starts(
    robot: AccountRobot,
    clock: CurrentState,
    entries: list[ScheduleEntry | SmartCleanSchedule],
    teams: tuple[TeamingConfiguration, ...],
    periods: tuple[DoNotDisturbSchedule, ...],
    after: datetime,
    until: datetime | None,
) -> list[HouseholdStart]:
    by_time: dict[datetime, list[ScheduleEntry | SmartCleanSchedule]] = {}
    for entry in entries:
        for instant in start_times(entry, after, until, clock.offset_events):
            by_time.setdefault(instant, []).append(entry)

    starts: list[HouseholdStart] = []
    for instant, group in by_time.items():
        quiet = during_quiet_hours(periods, robot.robot_id, instant)
        for entry in group:
            follow_ups = (
                tuple(team for team in teams if team.linked_from(entry))
                if isinstance(entry, ScheduleEntry)
                else ()
            )
            starts.append(
                HouseholdStart(
                    robot, instant, entry, follow_ups, quiet, len(group) > 1
                )
            )
    return starts
