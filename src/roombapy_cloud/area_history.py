"""Per-revision summaries of Classic room and zone visits."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .commands import AreaType
from .maps import MapVersion
from .missions import (
    Mission,
    RoomVisit,
    VisitStatus,
    ZoneVisit,
    net_visit_time,
)

type _Visit = RoomVisit | ZoneVisit
type _AreaKey = tuple[MapVersion, AreaType, str]


@dataclass(frozen=True, slots=True)
class AreaSummary:
    """One area on one revision. Times cover only reported visit intervals.

    Each report contributes once to report_count, even with repeated visits.
    Net visit time includes interrupted attempts and does not imply success.
    """

    version: MapVersion
    kind: AreaType
    area_id: str = field(repr=False)
    name: str | None = field(repr=False)
    report_count: int
    visits: tuple[_Visit, ...]
    net_visit_time: timedelta

    def count(self, status: VisitStatus | None) -> int:
        """Count visits with this status. None counts absent and unknown codes."""
        return sum(visit.status is status for visit in self.visits)

    @property
    def last_completed_at(self) -> datetime | None:
        """Latest end of a completed visit, independently of mission outcome."""
        return max(
            (
                v.ended_at
                for v in self.visits
                if v.status is VisitStatus.COMPLETE
            ),
            default=None,
        )


@dataclass(frozen=True, slots=True)
class FloorSummary:
    """Observed visits on one exact map revision.

    Each report contributes once to report_count. Overlapping room and zone
    visits count once in net_visit_time, which need not equal the sum of the
    individual area times. Missing timelines cannot be attributed to a floor.
    """

    version: MapVersion
    report_count: int
    areas: tuple[AreaSummary, ...]
    net_visit_time: timedelta


@dataclass(frozen=True, slots=True)
class AreaHistory:
    """A single robot's report window in first-seen area order.

    Missing timelines contribute no areas and make the overall time unknown.
    Overlapping areas count once in the total, so area times need not sum to it.
    Duplicate reports are retained as in mission_history().
    """

    report_count: int
    missing_timelines: int
    areas: tuple[AreaSummary, ...]
    net_visit_time: timedelta | None
    floors: tuple[FloorSummary, ...] = field(default=(), kw_only=True)

    @property
    def rooms(self) -> tuple[AreaSummary, ...]:
        return tuple(a for a in self.areas if a.kind is AreaType.ROOM)

    @property
    def zones(self) -> tuple[AreaSummary, ...]:
        return tuple(a for a in self.areas if a.kind is AreaType.ZONE)

    @classmethod
    def from_missions(cls, missions: Iterable[Mission]) -> "AreaHistory":
        """Summarize previously fetched missions without further cloud reads."""
        grouped: dict[_AreaKey, list[list[_Visit]]] = {}
        floor_groups: dict[MapVersion, list[list[_Visit]]] = {}
        reports = missing = 0
        total = timedelta()
        robot_id = None
        for mission in missions:
            if reports and mission.robot_id != robot_id:
                raise ValueError("Area history requires a single robot")
            robot_id = mission.robot_id
            reports += 1
            if mission.visits is None:
                missing += 1
                continue
            total += net_visit_time(mission.visits)
            current: dict[_AreaKey, list[_Visit]] = {}
            floor_visits: dict[MapVersion, list[_Visit]] = {}
            for visit in mission.visits:
                kind = (
                    AreaType.ROOM
                    if isinstance(visit, RoomVisit)
                    else AreaType.ZONE
                )
                key = visit.version, kind, visit.area_id
                current.setdefault(key, []).append(visit)
                floor_visits.setdefault(visit.version, []).append(visit)
            for key, visits in current.items():
                grouped.setdefault(key, []).append(visits)
            for version, visits in floor_visits.items():
                floor_groups.setdefault(version, []).append(visits)

        areas: list[AreaSummary] = []
        for (version, kind, area_id), groups in grouped.items():
            events = tuple(v for group in groups for v in group)
            names = {v.name for v in events if v.name is not None}
            areas.append(
                AreaSummary(
                    version,
                    kind,
                    area_id,
                    names.pop() if len(names) == 1 else None,
                    len(groups),
                    events,
                    sum(
                        (net_visit_time(group) for group in groups),
                        timedelta(),
                    ),
                )
            )
        areas_by_version: dict[MapVersion, list[AreaSummary]] = {}
        for area in areas:
            areas_by_version.setdefault(area.version, []).append(area)
        floors = tuple(
            FloorSummary(
                version,
                len(groups),
                tuple(areas_by_version[version]),
                sum((net_visit_time(group) for group in groups), timedelta()),
            )
            for version, groups in floor_groups.items()
        )
        return cls(
            reports,
            missing,
            tuple(areas),
            None if missing else total,
            floors=floors,
        )
