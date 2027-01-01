"""Offline summaries of normalized Classic mission reports."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta, tzinfo
from types import MappingProxyType

from .missions import IntervalKind, Mission, MissionOutcome


@dataclass(frozen=True, slots=True)
class ReportedTotal[T: (int, timedelta)]:
    """Sum of reported values and number of contributing reports.

    A zero sum from measured values is distinct from None, which means
    that no report contained a measurement.
    """

    total: T | None
    report_count: int


@dataclass(frozen=True, slots=True)
class ReportedRate:
    """Ratio of paired totals, restricted to positive denominators."""

    numerator: int
    denominator: int
    report_count: int

    @property
    def value(self) -> float | None:
        return self.numerator / self.denominator if self.denominator else None

    @classmethod
    def from_pairs(
        cls, pairs: Iterable[tuple[int | None, int | None]]
    ) -> "ReportedRate":
        top = bottom = count = 0
        for numerator, denominator in pairs:
            if (
                numerator is not None
                and denominator is not None
                and denominator > 0
            ):
                top += numerator
                bottom += denominator
                count += 1
        return cls(top, bottom, count)


def _total(values: Iterable[int | None]) -> ReportedTotal[int]:
    observed = [value for value in values if value is not None]
    return ReportedTotal(sum(observed) if observed else None, len(observed))


def _time_total(
    values: Iterable[timedelta | None],
) -> ReportedTotal[timedelta]:
    observed = [value for value in values if value is not None]
    return ReportedTotal(
        sum(observed, timedelta()) if observed else None, len(observed)
    )


@dataclass(frozen=True, slots=True)
class MissionHistorySummary:
    """Totals for a supplied history window, with measurement coverage.

    Counts distinguish completed, cancelled and other outcomes, including
    unknown service values. unknown_outcomes breaks down UNKNOWN by code.
    completion_statuses uses Classic's history classifications.
    All supplied reports are retained, including
    duplicates, as in mission_history(). Timelines describe finished events;
    the running counter and coverage totals do not require a timeline.
    Coverage counts repeated work. Rates include only reports with both
    readings and a positive denominator. recharged_fraction counts missions
    with at least one recharge among those reporting a recharge count.
    Channel counts keep missing (None) and placeholder zero separate.
    """

    report_count: int
    outcomes: Mapping[MissionOutcome, int] = field(hash=False)
    unknown_outcomes: Mapping[str, int] = field(hash=False)
    completion_statuses: Mapping[MissionOutcome, int] = field(hash=False)
    cleaning_minutes: ReportedTotal[int]
    reported_duration_minutes: ReportedTotal[int]
    paused_minutes: ReportedTotal[int]
    charging_minutes: ReportedTotal[int]
    area_sqft: ReportedTotal[int]
    dirt_events: ReportedTotal[int]
    recharges: ReportedTotal[int]
    evacuations: ReportedTotal[int]
    net_visit_time: ReportedTotal[timedelta]
    travel_time: ReportedTotal[timedelta]
    error_time: ReportedTotal[timedelta]
    mop_service_time: ReportedTotal[timedelta]
    evacuation_time: ReportedTotal[timedelta]
    sqft_per_cleaning_minute: ReportedRate
    dirt_events_per_sqft: ReportedRate
    recharged_fraction: ReportedRate
    wifi_channel_counts: Mapping[int | None, int] = field(hash=False)

    @property
    def completed_count(self) -> int:
        """Number of reports classified as completed."""
        return self.outcomes.get(MissionOutcome.COMPLETED, 0)

    @property
    def missing_timelines(self) -> int:
        """Reports without a finished visit timeline."""
        return self.report_count - self.net_visit_time.report_count

    @classmethod
    def from_missions(
        cls, missions: Iterable[Mission]
    ) -> "MissionHistorySummary":
        """Summarize already-read mission reports without further I/O."""
        reports = tuple(missions)
        return cls(
            report_count=len(reports),
            outcomes=MappingProxyType(Counter(m.outcome for m in reports)),
            unknown_outcomes=MappingProxyType(
                Counter(
                    m.outcome_code
                    for m in reports
                    if m.outcome is MissionOutcome.UNKNOWN
                )
            ),
            completion_statuses=MappingProxyType(
                Counter(m.completion_status for m in reports)
            ),
            cleaning_minutes=_total(m.cleaning_minutes for m in reports),
            reported_duration_minutes=_total(
                m.reported_duration_minutes for m in reports
            ),
            paused_minutes=_total(m.paused_minutes for m in reports),
            charging_minutes=_total(m.charging_minutes for m in reports),
            area_sqft=_total(m.area_sqft for m in reports),
            dirt_events=_total(m.dirt_events for m in reports),
            recharges=_total(m.recharges for m in reports),
            sqft_per_cleaning_minute=ReportedRate.from_pairs(
                (m.area_sqft, m.cleaning_minutes) for m in reports
            ),
            dirt_events_per_sqft=ReportedRate.from_pairs(
                (m.dirt_events, m.area_sqft) for m in reports
            ),
            recharged_fraction=ReportedRate.from_pairs(
                (int(m.recharges > 0), 1)
                for m in reports
                if m.recharges is not None
            ),
            wifi_channel_counts=MappingProxyType(
                Counter(m.wifi_channel for m in reports)
            ),
            evacuations=_total(m.evacuations for m in reports),
            net_visit_time=_time_total(m.net_visit_time for m in reports),
            travel_time=_time_total(m.travel_time for m in reports),
            error_time=_time_total(m.error_time for m in reports),
            mop_service_time=_time_total(m.mop_service_time for m in reports),
            evacuation_time=_time_total(
                m.interval_time(IntervalKind.EVACUATION) for m in reports
            ),
        )


def summarize_missions_by_day(
    missions: Iterable[Mission], *, timezone: tzinfo
) -> dict[date | None, MissionHistorySummary]:
    """Group entire reports by local start date, not report receipt date.

    Cross-midnight work belongs to the day the mission began. Reports
    without a known start are grouped under None. Dates preserve first-seen
    order, and days without reports are not invented.
    """
    groups: dict[date | None, list[Mission]] = {}
    for mission in missions:
        day = (
            None
            if mission.started_at is None
            else mission.started_at.astimezone(timezone).date()
        )
        groups.setdefault(day, []).append(mission)
    return {
        day: MissionHistorySummary.from_missions(reports)
        for day, reports in groups.items()
    }
