"""Classic gateway cleaning time estimates."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

from .commands import (
    AreaType,
    CommandParameters,
    MissionCommand,
    MissionParameters,
    read_parameters,
)
from .durations import (
    DurationEstimate,
    EstimateConfidence,
    estimate_confidence,
    estimate_minutes,
)
from .maps import Room, Zone


@dataclass(frozen=True, slots=True)
class TimeEstimate:
    """One estimated cleaning duration for a robot, whole map, room or zone.

    Multiple estimates can refer to the same area with different parameters.
    The service identifies the map without specifying a version.
    """

    robot_id: str = field(repr=False)
    minutes: int
    confidence: EstimateConfidence | str
    parameters: MissionParameters | None
    map_id: str | None = field(default=None, repr=False)
    area_type: AreaType | None = None
    area_id: str | None = None


@dataclass(frozen=True, slots=True)
class AreaPreview:
    """Exact match and available variants for a single room or zone."""

    area: Room | Zone
    estimated_minutes: int | None
    confidence: EstimateConfidence | str | None
    available_estimates: tuple[TimeEstimate, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class CleaningPreview:
    """An estimate before cleaning. Whole-home requests have no area rows.

    An unmatched target keeps its place and makes the total unknown.
    command is the exact payload shape read back, with the selected map
    revision, targets and preferences, so callers can verify it before sending.
    """

    estimated_minutes: int | None
    areas: tuple[AreaPreview, ...] = ()
    command: MissionCommand | None = field(default=None, repr=False)


_EMPTY_PARAMETERS = read_parameters({})
type _Variants = dict[MissionParameters | None, TimeEstimate]
type _ByArea = dict[tuple[AreaType | None, str | None], _Variants]


def estimates_by_area(
    estimates: Iterable[TimeEstimate], *, robot_id: str, map_id: str | None
) -> _ByArea:
    """Keep the first estimate per area and parameter set within the requested scope."""
    matches: _ByArea = {}
    for estimate in estimates:
        if estimate.robot_id != robot_id or estimate.map_id != map_id:
            continue
        params = estimate.parameters
        if params is not None and params.has_unknown_options:
            continue
        key = estimate.area_type, estimate.area_id
        variants = matches.setdefault(key, {})
        variants.setdefault(params or _EMPTY_PARAMETERS, estimate)
    # A first match rounded to zero cannot be replaced by a later variant.
    for (kind, _), variants in matches.items():
        if kind is not None:
            for params, estimate in tuple(variants.items()):
                if estimate.minutes <= 0:
                    del variants[params]
    return matches


def _area_estimates(
    command: MissionCommand, robot_id: str, estimates: Iterable[TimeEstimate]
) -> list[tuple[TimeEstimate | None, _Variants]]:
    """Match in request order, retaining repeated and unmatched targets."""
    if not command.targets or not command.map_id:
        return []
    if not command.matches_robot(robot_id):
        return []
    by_target = estimates_by_area(
        estimates, robot_id=robot_id, map_id=command.map_id
    )
    result: list[tuple[TimeEstimate | None, _Variants]] = []
    for target in command.targets:
        variants: _Variants = {}
        if isinstance(target.kind, AreaType):
            variants = by_target.get((target.kind, target.area_id), {})
        match = variants.get(target.parameters or _EMPTY_PARAMETERS)
        result.append((match, variants))
    return result


def _complete_minutes(
    matches: list[tuple[TimeEstimate | None, _Variants]],
) -> list[int] | None:
    minutes = [match.minutes for match, _ in matches if match is not None]
    return minutes if minutes and len(minutes) == len(matches) else None


def area_estimate_minutes(
    command: MissionCommand, robot_id: str, estimates: Iterable[TimeEstimate]
) -> list[int] | None:
    return _complete_minutes(_area_estimates(command, robot_id, estimates))


def cleaning_preview(
    command: MissionCommand,
    robot_id: str,
    areas: tuple[Room | Zone, ...],
    estimates: Iterable[TimeEstimate],
) -> CleaningPreview:
    if not areas:
        return CleaningPreview(
            command_estimate_minutes(command, robot_id, estimates),
            command=command,
        )
    matches = _area_estimates(command, robot_id, estimates)
    minutes = _complete_minutes(matches)
    return CleaningPreview(
        None if minutes is None else sum(minutes),
        tuple(
            AreaPreview(
                area,
                None if match is None else match.minutes,
                None if match is None else match.confidence,
                tuple(variants.values()),
            )
            for area, (match, variants) in zip(areas, matches, strict=True)
        ),
        command=command,
    )


def command_estimate_minutes(
    command: MissionCommand,
    robot_id: str | None,
    estimates: Iterable[TimeEstimate],
) -> int | None:
    """Estimate a single saved cleaning, excluding linked team actions."""
    if not robot_id or command.name not in ("start", "clean"):
        return None
    params = command.parameters
    if params is not None and params.team_id is not None:
        return None
    if command.select_all is False or (
        command.select_all is None and command.targets is not None
    ):
        minutes = area_estimate_minutes(command, robot_id, estimates)
        return None if minutes is None else sum(minutes)
    if not command.matches_robot(robot_id):
        return None
    matches = estimates_by_area(
        estimates, robot_id=robot_id, map_id=command.map_id
    )
    match = matches.get((None, None), {}).get(params or _EMPTY_PARAMETERS)
    return None if match is None else match.minutes


class TimeEstimateRow(DurationEstimate):
    params: NotRequired[CommandParameters]


class _Room(TypedDict):
    region_id: str
    time_estimates: list[TimeEstimateRow]


class ZoneEstimateRecord(TypedDict):
    zone_id: str
    time_estimates: list[TimeEstimateRow]


class _Map(TypedDict):
    pmap_id: str
    time_estimates: NotRequired[list[TimeEstimateRow]]
    regions: NotRequired[list[_Room]]
    zones: NotRequired[list[ZoneEstimateRecord]]


class TimeEstimateReport(TypedDict):
    robot_id: str
    time_estimates: NotRequired[list[TimeEstimateRow]]
    pmaps: NotRequired[list[_Map]]


def parse_time_estimates(
    report: TimeEstimateReport, *, robot_id: str
) -> list[TimeEstimate]:
    """Read every estimate variant in robot, map, room and zone order."""
    if report["robot_id"] != robot_id:
        raise ValueError("Time estimates belong to a different robot")
    result: list[TimeEstimate] = []

    def collect(
        rows: list[TimeEstimateRow],
        map_id: str | None = None,
        kind: AreaType | None = None,
        area_id: str | None = None,
    ) -> None:
        if kind is not None and not isinstance(area_id, str):
            raise TypeError("Expected an area ID string")
        for row in rows:
            minutes = estimate_minutes(row, source="gateway")
            if minutes is None:
                continue
            result.append(
                TimeEstimate(
                    robot_id,
                    minutes,
                    estimate_confidence(row),
                    read_parameters(
                        row.get("params"), region=kind is not None
                    ),
                    map_id,
                    kind,
                    area_id,
                )
            )

    collect(report.get("time_estimates", []))
    maps = report.get("pmaps", [])
    for entry in maps:
        map_id = entry["pmap_id"]
        collect(entry.get("time_estimates", []), map_id)
        rooms, zones = entry.get("regions", []), entry.get("zones", [])
        for room in rooms:
            collect(
                room["time_estimates"],
                map_id,
                AreaType.ROOM,
                room["region_id"],
            )
        for zone in zones:
            collect(
                zone["time_estimates"], map_id, AreaType.ZONE, zone["zone_id"]
            )
    return result
