"""Read-only links between Classic cleaning definitions."""

from dataclasses import dataclass, replace
from typing import Self

from .account import AccountRobot
from .commands import AreaTarget, AreaType, MissionCommand
from .favorites import Favorite
from .households import SmartCleanSchedule
from .maps import Room, SmartMap, Zone, matching_map
from .schedules import ScheduleEntry
from .teaming import TeamingConfiguration, TeamingTrigger

type MapTarget = SmartMap | Room | Zone


@dataclass(frozen=True, slots=True)
class CleaningDependencies:
    """Account snapshots reusable for multiple previews without any writes."""

    favorites: tuple[Favorite, ...]
    entries: tuple[ScheduleEntry, ...]
    smart_clean: tuple[SmartCleanSchedule, ...]
    teams: tuple[TeamingConfiguration, ...]
    unchecked_schedules: tuple[AccountRobot, ...]
    unchecked_teams: tuple[AccountRobot, ...]

    def affected_by(
        self, target: Favorite | MapTarget | TeamingConfiguration
    ) -> Self:
        """Find direct links and schedules that use affected favorites or teams.

        A floor includes all its revisions. Areas require matching revision
        identifiers when present. Team triggers only identify a floor and area.
        """
        if isinstance(target, TeamingConfiguration):
            return replace(
                self,
                entries=tuple(
                    e for e in self.entries if target.linked_from(e)
                ),
                favorites=(),
                teams=(),
                smart_clean=(),
            )
        favorites: tuple[Favorite, ...] = ()
        favorite_ids: set[str] = set()
        area: MapTarget | None = None
        if isinstance(target, Favorite):
            favorite_ids.add(target.favorite_id)
        else:
            area = target
            favorites = tuple(
                favorite
                for favorite in self.favorites
                if any(
                    _uses_area(target, cmd, cmd.robot_id)
                    for cmd in favorite.commands
                )
            )
            favorite_ids.update(f.favorite_id for f in favorites)

        def linked(command: MissionCommand, robot_id: str | None) -> bool:
            return command.favorite_id in favorite_ids or (
                area is not None and _uses_area(area, command, robot_id)
            )

        direct = tuple(
            entry
            for entry in self.entries
            if linked(entry.command_details, entry.robot_id)
        )
        teams = tuple(
            team
            for team in self.teams
            if linked(team.secondary_command, team.secondary_robot_id)
            or (
                area is not None
                and any(
                    _uses_trigger(area, trigger, team.primary_robot_id)
                    for trigger in team.triggers or ()
                )
            )
            or any(team.linked_from(entry) for entry in direct)
        )
        return replace(
            self,
            favorites=favorites,
            entries=tuple(
                entry
                for entry in self.entries
                if entry in direct
                or any(team.linked_from(entry) for team in teams)
            ),
            smart_clean=tuple(
                item
                for item in self.smart_clean
                if item.favorite_id in favorite_ids
            ),
            teams=teams,
        )


def _same_area(area: Room | Zone, link: AreaTarget | TeamingTrigger) -> bool:
    kind = AreaType.ROOM if isinstance(area, Room) else AreaType.ZONE
    return area.area_id == link.area_id and kind == link.kind


def _uses_area(
    target: MapTarget, command: MissionCommand, robot_id: str | None
) -> bool:
    if isinstance(target, SmartMap):
        return (
            target.matches_robot(robot_id)
            and target.version.map_id == command.map_id
        )
    if (
        matching_map(
            (target.smart_map,),
            robot_id=robot_id,
            map_id=command.map_id,
            map_version_id=command.map_version_id,
            user_map_version_id=command.user_map_version_id,
        )
        is None
    ):
        return False
    return any(_same_area(target, t) for t in command.targets or ())


def _uses_trigger(
    target: MapTarget, trigger: TeamingTrigger, robot_id: str
) -> bool:
    floor = target if isinstance(target, SmartMap) else target.smart_map
    if (
        not floor.matches_robot(robot_id)
        or floor.version.map_id != trigger.map_id
    ):
        return False
    return isinstance(target, SmartMap) or _same_area(target, trigger)
