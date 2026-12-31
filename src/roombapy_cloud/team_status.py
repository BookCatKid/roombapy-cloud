"""Paired Classic reports from the teaming gateway or live state streams."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass

from .account import AccountRobot
from .missions import Mission
from .shadows import CurrentState, RobotConnectivity
from .teaming import TeamingReport


@dataclass(frozen=True, slots=True)
class TeamRun:
    """One gateway report and both robots' matching mission records.

    A robot is None when unidentified or absent from the account. Missions
    are None without a reference or account robot, and empty if a requested
    history window had no match. Multiple matches are retained newest first.
    """

    report: TeamingReport
    vacuum: AccountRobot | None
    mop: AccountRobot | None
    vacuum_missions: tuple[Mission, ...] | None
    mop_missions: tuple[Mission, ...] | None

    @property
    def cleaning_minutes(self) -> int | None:
        """Sum of both cleaning counters when each mission is unambiguous."""
        if self.report.primary.robot_id == self.report.secondary_robot_id:
            return None
        if not self.vacuum_missions or len(self.vacuum_missions) != 1:
            return None
        if not self.mop_missions or len(self.mop_missions) != 1:
            return None
        vacuum = self.vacuum_missions[0].cleaning_minutes
        mop = self.mop_missions[0].cleaning_minutes
        return vacuum + mop


@dataclass(frozen=True, slots=True)
class TeamSnapshot:
    """Two independent reports for a possible vacuum and mop pair.

    Each state has its own timestamp and may describe a different team.
    Only gateway snapshots include connection reports. Neither source
    establishes that both robots are currently reachable.
    """

    vacuum: AccountRobot
    mop: AccountRobot
    vacuum_state: CurrentState
    mop_state: CurrentState
    vacuum_connection: RobotConnectivity | None = None
    mop_connection: RobotConnectivity | None = None

    @property
    def primary_ready(self) -> bool | None:
        """Whether the vacuum reported an idle cycle and clear readiness."""
        mission = self.vacuum_state.mission
        return mission.ready_as_team_primary if mission else None

    @property
    def matching_team_ids(self) -> bool | None:
        """Compare reported identifiers independently of event age or outcome."""
        first = self.vacuum_state.teaming
        second = self.mop_state.teaming
        if not first or not second or not first.team_id or not second.team_id:
            return None
        return first.team_id == second.team_id


async def watch_pair(
    vacuum: AccountRobot,
    mop: AccountRobot,
    primary: AsyncGenerator[CurrentState],
    secondary: AsyncGenerator[CurrentState],
) -> AsyncGenerator[TeamSnapshot]:
    """Keep one outstanding read per robot and close both on either stream's end."""

    async def read(
        stream: AsyncGenerator[CurrentState],
    ) -> CurrentState | None:
        return await anext(stream, None)

    async with aclosing(primary), aclosing(secondary):
        streams = (primary, secondary)
        latest: dict[int, CurrentState] = {}
        pending = {
            asyncio.create_task(read(s)): i for i, s in enumerate(streams)
        }
        try:
            while pending:
                done, _ = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                results = [(task, task.result()) for task in done]
                for task, state in results:
                    if state is None:
                        return
                    latest[pending.pop(task)] = state
                if len(latest) < 2:
                    continue
                yield TeamSnapshot(vacuum, mop, latest[0], latest[1])
                for i, stream in enumerate(streams):
                    if i not in pending.values():
                        pending[asyncio.create_task(read(stream))] = i
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
