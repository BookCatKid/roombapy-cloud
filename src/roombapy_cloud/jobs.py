"""Read-only current job view from Classic state and mission timelines."""

from dataclasses import dataclass
from datetime import datetime

from .commands import AreaType, MissionCommand, MissionParameters
from .maps import MapVersion
from .missions import (
    CleaningTimeEstimate,
    DockReturnReason,
    MissionTimeline,
    PlannedArea,
    TimelineEvent,
)
from .shadows import CurrentState, MissionStatus


@dataclass(frozen=True, slots=True)
class JobTargetOptions:
    """Options recorded for one target, without applying robot defaults."""

    kind: AreaType | str | None
    area_id: str
    parameters: MissionParameters | None = None


@dataclass(frozen=True, slots=True)
class JobOptions:
    """Options reported for the current job command.

    parameters holds command-level options. targets preserves per-area option
    sets in command order. Missing values do not imply robot defaults.
    """

    parameters: MissionParameters | None
    targets: tuple[JobTargetOptions, ...] = ()


@dataclass(frozen=True, slots=True)
class CurrentJob:
    """Read-only view of the current or most recent job.

    state is always available. timeline is None when timeline support is not
    confirmed, leaving active and remaining targets, options, interruption and
    estimated time unknown. The state mission still supplies phase, elapsed
    time and any recharge deadline.
    """

    state: CurrentState
    timeline: MissionTimeline | None = None
    timeline_supported: bool | None = None

    @property
    def mission(self) -> MissionStatus | None:
        return self.state.mission

    @property
    def elapsed_minutes(self) -> int | None:
        """Mission duration at the state timestamp, independent of the forecast."""
        mission = self.mission
        return None if mission is None else mission.elapsed_minutes

    @property
    def time_estimate(self) -> CleaningTimeEstimate | None:
        """Matched cleaning forecast, when requested and available."""
        return None if self.timeline is None else self.timeline.time_estimate

    @property
    def dock_return_reason(self) -> DockReturnReason | None:
        """Why the robot is currently traveling to the dock, when reported."""
        if self.timeline is None:
            return None
        trip = self.timeline.active_dock_return
        return None if trip is None else trip.dock_reason

    @property
    def recharge_ends_at(self) -> datetime | None:
        """Time the current recharge is due to end, when reported."""
        mission = self.state.mission
        return None if mission is None else mission.recharge_ends_at

    @property
    def minutes_until_recharged(self) -> int | None:
        mission = self.state.mission
        return None if mission is None else mission.minutes_until_recharged

    @property
    def command(self) -> MissionCommand | None:
        """Current request. The timeline retains the recorded command after completion."""
        return None if self.timeline is None else self.timeline.active_command

    @property
    def options(self) -> JobOptions | None:
        command = self.command
        if command is None:
            return None
        return JobOptions(
            command.parameters,
            tuple(
                JobTargetOptions(
                    target.kind, target.area_id, target.parameters
                )
                for target in command.targets or ()
            ),
        )

    @property
    def active_map_versions(self) -> frozenset[MapVersion] | None:
        """Map revisions observed in the current visits or crossings."""
        return (
            None
            if self.timeline is None
            else self.timeline.active_map_versions
        )

    @property
    def active_target(self) -> PlannedArea | None:
        return None if self.timeline is None else self.timeline.active_target

    @property
    def remaining_targets(self) -> tuple[PlannedArea, ...] | None:
        if self.timeline is None or self.timeline.area_plan is None:
            return None
        return self.timeline.area_plan.areas

    @property
    def interruption(self) -> TimelineEvent | None:
        if self.timeline is None:
            return None
        return self.timeline.current_interruption

    @property
    def estimated_minutes_remaining(self) -> int | None:
        if self.timeline is None:
            return None
        return self.timeline.estimated_minutes_remaining
