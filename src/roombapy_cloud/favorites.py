"""Account-level Classic favorites."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from time import time
from typing import NotRequired, Required, Self, TypedDict

from .account import AccountRobot
from .commands import (
    AreaTarget,
    Cleaning,
    CommandPayload,
    CommandRegion,
    MissionCommand,
    MissionParameters,
    PreparedCleaning,
    SmartCleanModification,
    cleaning_command,
    prepared_command,
    read_command,
)
from .estimates import TimeEstimate, command_estimate_minutes
from .maps import Room, SmartMap, Zone, matching_map
from .pads import PadWetness
from .preferences import CleaningPreferences
from .scores import (
    CleanScores,
    LastMissionFields,
    MapScores,
    read_last_mission,
)

DEFAULT_COMMAND_ID = "1"


def saved_favorite_id(value: object) -> str:
    if not isinstance(value, str) or value in ("", ".", "..", "-1"):
        raise ValueError("Expected a saved favorite ID")
    return value


@dataclass(frozen=True, slots=True)
class SmartCleanData:
    """Map revisions and source mission used for a Smart Clean recommendation."""

    robot_id: str = field(repr=False)
    map_id: str = field(repr=False)
    smart_clean_id: str = field(repr=False)
    active_map_version_id: str = field(repr=False)
    user_map_version_id: str = field(repr=False)
    updated_at: datetime
    last_updated_by: str
    last_mission_number: int | None
    last_mission_id: str | None = field(repr=False)
    last_mission_started_at: datetime | None

    def matching_scores(self, scores: CleanScores) -> MapScores | None:
        """Return one unambiguous score report for this recommendation and map revision."""
        matches = [
            entry
            for entry in scores.maps
            if isinstance(entry, MapScores)
            and entry.version.map_id == self.map_id
            and entry.version.version_id == self.active_map_version_id
            and entry.user_map_version_id == self.user_map_version_id
            and entry.smart_clean_id == self.smart_clean_id
        ]
        return matches[0] if len(matches) == 1 else None

    def matching_map(self, smart_maps: Iterable[SmartMap]) -> SmartMap | None:
        """Return the robot's matching active and user-edited map revision."""
        return matching_map(
            smart_maps,
            robot_id=self.robot_id,
            map_id=self.map_id,
            map_version_id=self.active_map_version_id,
            user_map_version_id=self.user_map_version_id,
        )


@dataclass(frozen=True, slots=True)
class Favorite:
    """A saved favorite, retaining every command in service order."""

    favorite_id: str = field(repr=False)
    name: str | None = field(repr=False)
    commands: tuple[MissionCommand, ...]
    order: str | None
    display_order: int
    is_default: bool
    hidden: bool
    cloud_capable: bool
    color: str | None = None
    smart_clean: bool = False
    recommendation_id: str | None = field(default=None, repr=False)
    has_unknown_options: bool = False
    smart_clean_data: SmartCleanData | None = None

    def __post_init__(self) -> None:
        _ = saved_favorite_id(self.favorite_id)

    def with_area_names(self, smart_maps: Iterable[SmartMap]) -> Self:
        """Resolve each saved cleaning against the matching map revisions."""
        maps = tuple(smart_maps)
        if self.smart_clean_data is not None:
            match = self.smart_clean_data.matching_map(maps)
            maps = () if match is None else (match,)
        return replace(
            self,
            commands=tuple(
                command.with_area_names(maps) for command in self.commands
            ),
        )

    def estimated_minutes(
        self, estimates: Iterable[TimeEstimate]
    ) -> int | None:
        """Return the single cleaning estimate, or None for teams or missing matches."""
        if len(self.commands) != 1:
            return None
        (command,) = self.commands
        return command_estimate_minutes(command, command.robot_id, estimates)


@dataclass(frozen=True, slots=True, kw_only=True)
class FavoriteDraft:
    """One cleaning or a vacuum/mop pair in editor order.

    The client allows pairs with unconfirmed teaming support. Check
    AccountRobot.can_team_with before submitting to require known support.
    """

    name: str = field(repr=False)
    color: str
    display_order: int
    cleanings: tuple[Cleaning, ...]

    @classmethod
    def from_saved(
        cls,
        favorite: Favorite,
        robots: Iterable[AccountRobot],
        *,
        smart_maps: Iterable[SmartMap] = (),
    ) -> Self:
        """Restore an editable favorite only when its commands round-trip."""
        if favorite.smart_clean or favorite.has_unknown_options:
            raise ValueError("Favorite contains unsupported editor options")
        if favorite.name is None or favorite.color is None:
            raise ValueError("Editing requires a favorite name and color")
        participants = {robot.robot_id: robot for robot in robots}
        maps = tuple(smart_maps)
        cleanings: list[Cleaning] = []
        for saved in favorite.commands:
            if saved.robot_id is None or saved.robot_id not in participants:
                raise ValueError("Favorite robot is missing from this account")
            cleaning = _saved_cleaning(
                participants[saved.robot_id], saved, maps, None
            )
            if read_command(_favorite_command(cleaning)) != saved:
                raise ValueError(
                    "Favorite command cannot be edited without losing options"
                )
            cleanings.append(cleaning)
        return cls(
            name=favorite.name,
            color=favorite.color,
            display_order=favorite.display_order,
            cleanings=tuple(cleanings),
        )

    @classmethod
    def for_robot(
        cls,
        robot: AccountRobot,
        name: str,
        *,
        color: str,
        display_order: int,
        areas: Sequence[Room | Zone] | None = None,
        ordered: bool = False,
        preferences: CleaningPreferences | None = None,
    ) -> Self:
        """Build a single-robot favorite. Omit areas to clean the whole home."""
        if areas is None:
            if ordered:
                raise ValueError(
                    "Ordering requires an explicit area selection"
                )
            cleaning = Cleaning(robot=robot, preferences=preferences)
        else:
            cleaning = Cleaning.for_areas(
                robot, areas, ordered=ordered, preferences=preferences
            )
        return cls(
            name=name,
            color=color,
            display_order=display_order,
            cleanings=(cleaning,),
        )


class _SmartCleanToken(TypedDict):
    robot_id: str
    pmap_id: str


class SmartCleanRecord(TypedDict):
    pmap_id: str
    smart_clean_id: str
    active_pmapv_id: str
    user_pmapv_id: str
    updated_ts: int
    last_updated_by: str
    mission_last_processed: NotRequired[LastMissionFields | None]
    commanddefs: list[CommandPayload]


class FavoriteRecord(TypedDict, total=False):
    favorite_id: Required[str]
    name: str
    color: str
    recommendation_id: str
    smart_clean: _SmartCleanToken
    smart_clean_data: SmartCleanRecord
    commanddefs: list[CommandPayload]
    order: str
    display_order: int
    default: bool
    hidden: bool
    cloud_capable: bool
    deleted: bool


def _smart_clean_data(
    raw: SmartCleanRecord | None, token: _SmartCleanToken | None
) -> SmartCleanData | None:
    if raw is None or token is None:
        return None
    if raw["pmap_id"] != token["pmap_id"]:
        raise ValueError("Conflicting Smart Clean map IDs")
    last = read_last_mission(raw.get("mission_last_processed"))
    return SmartCleanData(
        robot_id=token["robot_id"],
        map_id=raw["pmap_id"],
        smart_clean_id=raw["smart_clean_id"],
        active_map_version_id=raw["active_pmapv_id"],
        user_map_version_id=raw["user_pmapv_id"],
        updated_at=datetime.fromtimestamp(raw["updated_ts"], UTC),
        last_updated_by=raw["last_updated_by"],
        last_mission_number=None if last is None else last.number,
        last_mission_id=None if last is None else last.mission_id,
        last_mission_started_at=None if last is None else last.started_at,
    )


def parse_favorites(
    records: list[FavoriteRecord], *, smart_maps: Iterable[SmartMap] = ()
) -> list[Favorite]:
    """Read non-deleted favorites, including hidden ones, in gateway order."""
    maps = tuple(smart_maps)
    favorites: list[Favorite] = []
    for row in records:
        for key, value in row.items():
            if (
                key in ("deleted", "hidden", "default", "cloud_capable")
                and type(value) is not bool
            ):
                raise TypeError(f"Expected a boolean favorite field: {key}")
        if row.get("deleted", False):
            continue
        commands = row.get("commanddefs", [])
        raw = row.get("smart_clean_data")
        token = row.get("smart_clean")
        data = _smart_clean_data(raw, token)
        smart = (
            token is not None
            or raw is not None
            or any(
                "smart_clean_id" in cmd or "smart_clean_modified" in cmd
                for cmd in commands
            )
        )
        favorites.append(
            Favorite(
                favorite_id=row["favorite_id"],
                name=row.get("name"),
                color=row.get("color"),
                recommendation_id=row.get("recommendation_id"),
                smart_clean=smart,
                smart_clean_data=data,
                commands=tuple(read_command(cmd) for cmd in commands),
                has_unknown_options=(
                    raw is not None
                    and token is not None
                    and raw["commanddefs"] != commands
                )
                or any(
                    cmd.keys() - CommandPayload.__annotations__.keys()
                    or any(
                        region.keys() - CommandRegion.__annotations__.keys()
                        for region in cmd.get("regions", [])
                    )
                    for cmd in commands
                ),
                order=row.get("order"),
                display_order=row.get("display_order", 0),
                is_default=row.get("default", False),
                hidden=row.get("hidden", False),
                cloud_capable=row.get("cloud_capable", True),
            )
        )
    if maps:
        return [favorite.with_area_names(maps) for favorite in favorites]
    return favorites


def _preferences(
    params: MissionParameters | None,
) -> CleaningPreferences | None:
    if params is None:
        return None
    level = params.reusable_pad_wetness
    return CleaningPreferences(
        passes=params.passes,
        vacuum_power=params.vacuum_power,
        careful_drive=params.careful_drive,
        operating_mode=params.operating_mode,
        pad_wetness=level if isinstance(level, PadWetness) else None,
        scrub=params.scrub,
    )


def _saved_cleaning(
    robot: AccountRobot,
    saved: MissionCommand,
    maps: tuple[SmartMap, ...],
    data: SmartCleanData | None,
) -> Cleaning:
    if (
        saved.name != "start"
        or saved.timestamp is not None
        or saved.initiator is not None
        or saved.event is not None
    ):
        raise ValueError("Expected a saved start definition")
    smart_map = None
    if data is not None:
        if robot.capabilities.supports_smart_clean is False:
            raise ValueError("Robot does not support Smart Clean")
        if (
            data.robot_id != robot.robot_id
            or data.map_id != saved.map_id
            or not data.smart_clean_id
            or data.smart_clean_id != saved.smart_clean_id
            or not data.active_map_version_id
            or not data.user_map_version_id
            or saved.map_version_id not in (None, data.active_map_version_id)
            or saved.user_map_version_id
            not in (None, data.user_map_version_id)
            or saved.select_all is True
            or saved.smart_clean_modified
            not in (None, SmartCleanModification.UNMODIFIED)
        ):
            raise ValueError(
                "Expected a matching unmodified Smart Clean recommendation"
            )
        smart_map = data.matching_map(maps)
    elif (
        saved.smart_clean_id is not None
        or saved.smart_clean_modified is not None
    ):
        raise ValueError("Missing Smart Clean recommendation")
    elif saved.select_all is not True and saved.user_map_version_id:
        smart_map = matching_map(
            maps,
            robot_id=robot.robot_id,
            map_id=saved.map_id,
            map_version_id=saved.map_version_id,
            user_map_version_id=saved.user_map_version_id,
        )

    if saved.select_all is not True:
        if saved.targets is None or saved.ordered is None:
            raise ValueError("Incomplete favorite area selection")
        if smart_map is None:
            raise ValueError("This favorite requires a matching current map")
        targets = tuple(
            AreaTarget(
                t.area_id, t.kind, preferences=_preferences(t.parameters)
            )
            for t in saved.targets
        )
        return Cleaning(
            robot=robot,
            smart_map=smart_map,
            targets=targets,
            tag_ids=saved.tag_ids,
            ordered=saved.ordered,
            preferences=_preferences(saved.parameters),
        )
    if saved.targets or saved.tag_ids:
        raise ValueError("Conflicting favorite area selection")
    return Cleaning.for_home(robot, preferences=_preferences(saved.parameters))


def _prepare_favorite_start(
    robot: AccountRobot,
    saved: MissionCommand,
    maps: tuple[SmartMap, ...],
    data: SmartCleanData | None,
    favorite_id: str | None,
) -> PreparedCleaning:
    cleaning = _saved_cleaning(robot, saved, maps, data)
    command = cleaning_command(cleaning, smart_clean_region=data is not None)
    if favorite_id is not None:
        command["favorite_id"] = favorite_id
    if data is not None:
        command["smart_clean_id"] = data.smart_clean_id
        if saved.smart_clean_modified is not None:
            command["smart_clean_modified"] = int(saved.smart_clean_modified)
        # CommandDef emits an empty version when omitted by the recommendation.
        command["user_pmapv_id"] = saved.user_map_version_id or ""
    # Never silently drop settings the current command builder cannot express.
    prepared = prepared_command(cleaning, command)
    rebuilt = prepared.command
    if rebuilt.parameters != saved.parameters or (
        prepared.smart_map is not None and rebuilt.targets != saved.targets
    ):
        raise ValueError("Unsupported favorite cleaning options")
    return prepared


def _prepare_favorite_starts(
    favorite: Favorite,
    robots: tuple[AccountRobot, ...],
    smart_maps: Iterable[SmartMap],
) -> tuple[PreparedCleaning, ...]:
    if favorite.has_unknown_options or not favorite.cloud_capable:
        raise ValueError("Expected a cloud favorite with supported commands")
    if favorite.smart_clean and (
        favorite.smart_clean_data is None or len(robots) != 1
    ):
        raise ValueError(
            "Expected a complete single-robot Smart Clean recommendation"
        )
    saved = {item.robot_id: item for item in favorite.commands}
    if (
        any(not robot.robot_id for robot in robots)
        or len(favorite.commands) != len(robots)
        or len(saved) != len(robots)
        or set(saved) != {r.robot_id for r in robots}
    ):
        raise ValueError("Favorite commands must match the selected robots")
    maps = tuple(smart_maps)
    favorite_id = (
        favorite.favorite_id
        if robots[0].capabilities.supports_map_upload
        else None
    )
    return tuple(
        _prepare_favorite_start(
            robot,
            saved[robot.robot_id],
            maps,
            favorite.smart_clean_data,
            favorite_id,
        )
        for robot in robots
    )


def prepare_favorite(
    favorite: Favorite,
    robot: AccountRobot,
    smart_maps: Iterable[SmartMap] = (),
) -> PreparedCleaning:
    """Resolve one saved favorite for one robot to its exact start command."""
    (prepared,) = _prepare_favorite_starts(favorite, (robot,), smart_maps)
    return prepared


def favorite_starts(
    favorite: Favorite,
    robots: tuple[AccountRobot, ...],
    smart_maps: Iterable[SmartMap],
) -> tuple[CommandPayload, ...]:
    """Build fresh commands in execution order after checking every participant."""
    return tuple(
        item.to_payload()
        for item in _prepare_favorite_starts(favorite, robots, smart_maps)
    )


class FavoriteWriteRecord(TypedDict):
    version: str
    name: str
    color: str
    display_order: int
    default: bool
    deleted: bool
    hidden: bool
    cloud_capable: bool
    modification_secs: str
    order: str
    commanddefs: list[CommandPayload]
    recommendation_id: NotRequired[str]


def _favorite_command(cleaning: Cleaning) -> CommandPayload:
    # Android creates a separate default CommandDef for each robot.
    return {
        **cleaning_command(cleaning),
        "id": DEFAULT_COMMAND_ID,
        "robot_id": cleaning.robot.robot_id,
        "select_all": cleaning.smart_map is None,
    }


def favorite_payload(
    draft: FavoriteDraft, existing: Favorite | None
) -> FavoriteWriteRecord:
    if existing is not None and existing.smart_clean:
        raise ValueError("Cannot replace a Smart Clean favorite")
    if len(draft.cleanings) not in (1, 2):
        raise ValueError("A favorite needs one cleaning or a vacuum/mop pair")
    if not -128 <= draft.display_order <= 127:
        raise ValueError("Expected a signed byte for favorite display order")
    if len(draft.cleanings) == 2:
        first, second = draft.cleanings
        if first.robot.can_team_with(second.robot) is False:
            raise ValueError("Robots cannot form a vacuum/mop team")
    payload: FavoriteWriteRecord = {
        "version": "1.0.0",
        "name": draft.name.strip(" \t\n\r\v\f"),
        "color": draft.color,
        "display_order": draft.display_order,
        "default": existing.is_default if existing else False,
        "deleted": False,
        "hidden": existing.hidden if existing else False,
        "cloud_capable": existing.cloud_capable if existing else True,
        "modification_secs": str(int(time())),
        # Android initializes loaded favorites with Favorite.TEAMING_ORDER.
        "order": "series" if existing is not None else "",
        "commanddefs": [_favorite_command(item) for item in draft.cleanings],
    }
    if existing is not None and existing.recommendation_id is not None:
        payload["recommendation_id"] = existing.recommendation_id
    return payload
