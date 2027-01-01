"""Read-only Classic notification center events."""

import json
from calendar import Day
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from enum import IntFlag, StrEnum
from math import isfinite
from typing import NotRequired, TypedDict, cast

from .surveys import SurveyReference


class NotificationFlag(IntFlag):
    DELETED = 1
    READ = 2
    ACCEPTED = 4
    FEEDBACK_SUBMITTED = 8
    RECOMMENDATION_SUBMITTED = 16
    HIGH_PRIORITY = 128
    CONTEXTUAL_MESSAGE_SEEN = 256
    PUSH_NOTIFICATION_SEEN = 512


class NotificationState(StrEnum):
    UNREAD = "unread"
    READ = "read"
    DISMISSED = "dismissed"
    FEEDBACK_SUBMITTED = "feedback_submitted"


class NotificationKind(StrEnum):
    NOTIFICATION = "Notification"
    NOTIFICATION_2 = "Notification2"
    BANNER = "Banner"
    BETA_SURVEY = "BetaSurvey"
    CONTEXTUAL_MESSAGE = "ContextualMessage"
    NON_DISMISSIBLE_MESSAGE = "ContextualMessageNonDismissible"
    COMMERCE = "eCommerce"
    MAP_RECOMMENDATION = "MapRecommendation"
    MISSION_SURVEY = "MissionSurvey"
    NPS_SURVEY = "NpsSurvey"
    IMAGE_REVIEW = "SecureImageReviewNotification"
    SCHEDULE_RECOMMENDATION = "SmartScheduleRecommendation"
    SPACE_CHANGED = "SpaceChanged"
    ZONE_RECOMMENDATION = "CBOZoneRecommendation"
    UNKNOWN = "unknown"


class NotificationAction(StrEnum):
    """Destination offered by the notification. Reading it performs no action."""

    CONTENT = "content"
    KEEP_OUT_ZONE = "koz-v1.0.0"
    SCHEDULE = "schedule-v1.0.0"
    SUGGESTED_SCHEDULE = "suggested_schedule"
    SCRIPTED_NAVIGATION = "scripted_navigation"
    WEB_VIEW = "webview"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RecommendedCleaning:
    """A scored local start time. A missing room ID means clean everywhere."""

    day: Day
    local_time: time
    score: float
    room_id: str | None = field(repr=False)
    map_id: str | None = field(repr=False)
    version_id: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class ScheduleRecommendation:
    """Highest scoring suggestions for the requested count, independent of saved schedules."""

    version: str
    timezone: str | None = field(repr=False)
    suggestions: tuple[RecommendedCleaning, ...]


@dataclass(frozen=True, slots=True)
class NotificationContent:
    """One content block. Text and resource IDs can be supplied independently."""

    display_order: int | None
    text: str | None = field(repr=False)
    text_id: str | None = field(repr=False)
    html: str | None = field(repr=False)
    html_id: str | None = field(repr=False)
    image_id: str | None = field(repr=False)
    webview_url: str | None = field(repr=False)
    script_id: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Notification:
    """A robot-scoped event. Repeated object IDs may have distinct event IDs."""

    robot_id: str = field(repr=False)
    event_id: str = field(repr=False)
    object_id: str | None = field(repr=False)
    kind: NotificationKind
    raw_kind: str
    flags: NotificationFlag
    starts_at: datetime
    ends_at: datetime | None
    expires_at: datetime | None
    state_updated_at: datetime | None
    content_id: int
    content_version: int
    category: str | None = field(repr=False)
    category_id: str | None = field(repr=False)
    headline: str | None = field(repr=False)
    headline_id: str | None = field(repr=False)
    action_type: NotificationAction | None
    raw_action_type: str | None
    content: tuple[NotificationContent, ...]
    schedule_recommendation: ScheduleRecommendation | None = field(
        default=None, repr=False
    )
    surveys: tuple[SurveyReference, ...] = ()

    @property
    def is_read(self) -> bool:
        """Read bit independent of dismissal or feedback."""
        return NotificationFlag.READ in self.flags

    @property
    def state(self) -> NotificationState:
        """Resolve the event state using Classic notification center precedence."""
        if self.flags & (NotificationFlag.DELETED | NotificationFlag.ACCEPTED):
            return NotificationState.DISMISSED
        if (
            self.kind == NotificationKind.MAP_RECOMMENDATION
            and NotificationFlag.RECOMMENDATION_SUBMITTED in self.flags
        ):
            return NotificationState.DISMISSED
        if NotificationFlag.FEEDBACK_SUBMITTED in self.flags:
            if self.kind in (
                NotificationKind.BETA_SURVEY,
                NotificationKind.MISSION_SURVEY,
                NotificationKind.NPS_SURVEY,
            ):
                return NotificationState.DISMISSED
            return NotificationState.FEEDBACK_SUBMITTED
        return (
            NotificationState.READ
            if self.is_read
            else NotificationState.UNREAD
        )


@dataclass(frozen=True, slots=True)
class NotificationBatch:
    """A gateway window on subscription or a batch of incoming account events."""

    is_snapshot: bool
    items: tuple[Notification, ...]


class _Block(TypedDict, total=False):
    display_order: int
    numberOfSchedulesToDisplay: str | None
    content_text: str | None
    content_text_id: str | None
    html: str | None
    html_id: str | None
    image_id: str | None
    webview_url: str | None
    script_id: str | None


class RecommendationDayScore(TypedDict):
    start_time: float | None
    score: float | None


class RecommendationRegion(TypedDict):
    region_id: object
    pmap_id: NotRequired[str | None]
    pmapv_id: NotRequired[str | None]
    schedule: NotRequired[dict[str, RecommendationDayScore]]


class _Schedule(TypedDict, total=False):
    regions: list[RecommendationRegion]


class _ResponseItem(TypedDict):
    response_type: str
    survey_id: NotRequired[str]


class _Content(TypedDict, total=False):
    responses: list[_ResponseItem]
    recommendedSchedule: _Schedule
    schedulingVersion: str
    timezone: str
    category_title_text: str | None
    category_title_id: str | None
    headline_text: str | None
    headline_text_id: str | None
    action_type: str
    action_payload: list[_Block] | None


class _Details(TypedDict):
    details_type: str
    details_content_id: int
    details_content_version: int
    details_content: _Content


class NotificationEvent(TypedDict):
    robot_id: str
    event_id: str
    event_object_id: NotRequired[str]
    event_type: str
    event_state: int
    event_state_last_updated_ts: NotRequired[int]
    start_time: int
    end_time: NotRequired[int]
    expires: NotRequired[int]
    event_details: _Details


class NotificationResponse(TypedDict):
    events: list[NotificationEvent]


class _Message(TypedDict):
    event_type: str
    event_object: NotificationResponse | NotificationEvent


def read_notification_message(
    payload: bytes, robot_id: str
) -> list[Notification]:
    """Select one robot from a shared Classic user event topic."""
    message = cast("_Message", json.loads(payload))
    if message["event_type"] != "MessageCenterEvent":
        return []
    body = message["event_object"]
    rows = cast("list[NotificationEvent]", body.get("events", [body]))
    selected = [row for row in rows if row["robot_id"] == robot_id]
    return _notifications(selected, robot_id)


def _instant(seconds: int | None) -> datetime | None:
    if seconds is None:
        return None
    if type(seconds) is not int:
        raise TypeError("Expected a notification timestamp in seconds")
    return datetime.fromtimestamp(seconds, UTC)


def _block(row: _Block) -> NotificationContent:
    order = row.get("display_order")
    if order is not None and type(order) is not int:
        raise TypeError("Expected an integer display order")
    return NotificationContent(
        display_order=order,
        text=row.get("content_text"),
        text_id=row.get("content_text_id"),
        html=row.get("html"),
        html_id=row.get("html_id"),
        image_id=row.get("image_id"),
        webview_url=row.get("webview_url"),
        script_id=row.get("script_id"),
    )


_DAYS = {
    "Sun": Day.SUNDAY,
    "Mon": Day.MONDAY,
    "Tue": Day.TUESDAY,
    "Wed": Day.WEDNESDAY,
    "Thur": Day.THURSDAY,
    "Fri": Day.FRIDAY,
    "Sat": Day.SATURDAY,
}


def _recommendation(
    content: _Content, blocks: list[_Block]
) -> ScheduleRecommendation | None:
    version = content.get("schedulingVersion")
    schedule = content.get("recommendedSchedule")
    if version not in ("1.0", "2.0") or schedule is None:
        return None
    count_text = next(
        (
            value
            for block in blocks
            if (value := block.get("numberOfSchedulesToDisplay")) is not None
        ),
        None,
    )
    if not count_text or not count_text.isdecimal():
        return None
    count = int(count_text)
    if count < 1:
        return None
    regions = schedule.get("regions")
    if regions is None:
        return None
    candidates: list[tuple[float, Day, float, str, RecommendationRegion]] = []
    for region in regions:
        room = region["region_id"]
        if not isinstance(room, str):
            continue
        days = region.get("schedule")
        if days is None:
            return None
        for key, day in _DAYS.items():
            entry = days.get(key)
            if not isinstance(entry, dict):
                return None
            start = entry["start_time"]
            score = entry["score"]
            if start is None and score is None:
                continue
            if start is None or score is None:
                return None
            if type(start) not in (int, float) or type(score) not in (
                int,
                float,
            ):
                return None
            if score > 0 and isfinite(score):
                candidates.append((score, day, start, room, region))
    if len(candidates) < count:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    suggestions: list[RecommendedCleaning] = []
    for score, day, start, room, region in candidates[:count]:
        if not 0 <= start < 86400:
            return None
        hour, minute = divmod(int(start / 60), 60)
        if minute % 15:
            return None
        suggestions.append(
            RecommendedCleaning(
                day=day,
                local_time=time(hour, minute),
                score=score,
                room_id=None if room == "__all__" else room,
                map_id=region.get("pmap_id"),
                version_id=region.get("pmapv_id"),
            )
        )
    return ScheduleRecommendation(
        version, content.get("timezone"), tuple(suggestions)
    )


def parse_notifications(
    response: NotificationResponse, *, robot_id: str
) -> list[Notification]:
    """Read HKC events in gateway order, retaining dismissed and expired entries."""
    rows = response["events"]
    return _notifications(rows, robot_id)


def _notifications(
    rows: list[NotificationEvent], robot_id: str
) -> list[Notification]:
    result: list[Notification] = []
    for row in rows:
        if row["event_type"] != "HKC":
            continue
        if row["robot_id"] != robot_id:
            raise ValueError("Notification belongs to another robot")
        event_id = row["event_id"]
        details = row["event_details"]
        raw_kind = details["details_type"]
        if not event_id or not raw_kind:
            raise ValueError("Expected a notification ID and type")
        flags = row["event_state"]
        if type(flags) is not int or flags < 0:
            raise ValueError("Expected a nonnegative notification bitmask")
        start = row["start_time"]
        if type(start) is not int or start <= 0:
            raise ValueError(
                "Expected a positive notification start timestamp"
            )
        if (
            type(details["details_content_id"]) is not int
            or type(details["details_content_version"]) is not int
        ):
            raise TypeError(
                "Expected a numeric notification content ID and version"
            )
        content = details["details_content"]
        kind = (
            NotificationKind(raw_kind)
            if raw_kind in NotificationKind
            else NotificationKind.UNKNOWN
        )
        raw_action = content.get("action_type")
        action = None
        if raw_action is not None:
            action = (
                NotificationAction(raw_action)
                if raw_action in NotificationAction
                else NotificationAction.UNKNOWN
            )
        blocks = content.get("action_payload")
        if blocks is None:
            blocks = []
        responses = content.get("responses", [])
        surveys: list[SurveyReference] = []
        for response_item in responses:
            if response_item["response_type"] != "Survey":
                continue
            if "survey_id" not in response_item:
                raise ValueError("Missing notification survey ID")
            surveys.append(
                SurveyReference(robot_id, event_id, response_item["survey_id"])
            )
        result.append(
            Notification(
                surveys=tuple(surveys),
                robot_id=robot_id,
                event_id=event_id,
                object_id=row.get("event_object_id"),
                kind=kind,
                raw_kind=raw_kind,
                flags=NotificationFlag(flags),
                starts_at=datetime.fromtimestamp(start, UTC),
                ends_at=_instant(row.get("end_time")),
                expires_at=_instant(row.get("expires")),
                state_updated_at=_instant(
                    row.get("event_state_last_updated_ts")
                ),
                content_id=details["details_content_id"],
                content_version=details["details_content_version"],
                category=content.get("category_title_text"),
                category_id=content.get("category_title_id"),
                headline=content.get("headline_text"),
                headline_id=content.get("headline_text_id"),
                action_type=action,
                raw_action_type=raw_action,
                content=tuple(_block(block) for block in blocks),
                schedule_recommendation=_recommendation(content, blocks)
                if kind == NotificationKind.SCHEDULE_RECOMMENDATION
                else None,
            )
        )
    return result
