"""Classic household clean scores."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Never, NotRequired, TypedDict

from .maps import MapVersion, SmartMap


@dataclass(frozen=True, slots=True)
class RoomScore:
    """A score from zero to one, or None for an unknown reading."""

    room_id: str
    name: str | None = field(repr=False)
    score: float | None
    updated_at: datetime
    updated_by: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ScoredMission:
    number: int
    mission_id: str = field(repr=False)
    started_at: datetime


@dataclass(frozen=True, slots=True)
class MapScores:
    version: MapVersion
    user_map_version_id: str = field(repr=False)
    smart_clean_id: str = field(repr=False)
    last_processed: ScoredMission | None
    rooms: tuple[RoomScore, ...]


@dataclass(frozen=True, slots=True)
class CleanScoreError:
    map_id: str = field(repr=False)
    code: int
    description: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CleanScores:
    ranges: tuple[float, ...]
    maps: tuple[MapScores | CleanScoreError, ...]


class _Region(TypedDict):
    region_id: str
    clean_score: float
    updated_ts: int
    last_updated_by: str


class LastMissionFields(TypedDict):
    nMssn: int
    missionId: str
    startTime: int


def read_last_mission(
    mission: LastMissionFields | None,
) -> ScoredMission | None:
    if mission is None:
        return None
    return ScoredMission(
        mission["nMssn"],
        mission["missionId"],
        datetime.fromtimestamp(mission["startTime"], UTC),
    )


class _Error(TypedDict):
    code: int
    description: str


class _MapError(TypedDict):
    pmap_id: str
    error: _Error


class CleanScoreMapRecord(TypedDict):
    error: NotRequired[Never]
    pmap_id: str
    active_pmapv_id: str
    user_pmapv_id: str
    smart_clean_id: str
    mission_last_processed: NotRequired[LastMissionFields | None]
    regions: list[_Region]


class CleanScoreReport(TypedDict):
    clean_scores: list[CleanScoreMapRecord | _MapError]
    clean_score_ranges: list[float]


def _number(value: float) -> float:
    if type(value) not in (int, float):
        raise TypeError("Expected a numeric clean score")
    return float(value)


def parse_clean_scores(
    report: CleanScoreReport, *, smart_maps: Iterable[SmartMap] = ()
) -> CleanScores:
    """Resolve room names only for matching active and user map revisions."""
    maps = tuple(smart_maps)
    results: list[MapScores | CleanScoreError] = []
    for row in report["clean_scores"]:
        map_id = row["pmap_id"]
        if "error" in row:
            error = row["error"]
            results.append(
                CleanScoreError(map_id, error["code"], error["description"])
            )
            continue
        version = MapVersion(map_id, row["active_pmapv_id"])
        user_version = row["user_pmapv_id"]
        matches = [
            m
            for m in maps
            if m.version == version and m.user_map_version_id == user_version
        ]
        processed = read_last_mission(row.get("mission_last_processed"))
        rooms: list[RoomScore] = []
        for region in row["regions"]:
            room_id = region["region_id"]
            names = {
                m.rooms.get(room_id) for m in matches if m.rooms is not None
            }
            score = _number(region["clean_score"])
            rooms.append(
                RoomScore(
                    room_id,
                    names.pop() if len(names) == 1 else None,
                    score if 0 <= score <= 1 else None,
                    datetime.fromtimestamp(region["updated_ts"], UTC),
                    region["last_updated_by"],
                )
            )
        results.append(
            MapScores(
                version,
                user_version,
                row["smart_clean_id"],
                processed,
                tuple(rooms),
            )
        )
    return CleanScores(
        tuple(_number(x) for x in report["clean_score_ranges"]), tuple(results)
    )
