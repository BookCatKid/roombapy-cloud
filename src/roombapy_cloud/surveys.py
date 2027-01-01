"""Read-only surveys referenced by Classic notifications."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import NotRequired, TypedDict, override


class SurveyQuestionKind(StrEnum):
    THUMBS_UP_DOWN = "thumbs_up_down"
    SINGLE_CHOICE = "radio"
    NET_PROMOTER_SCORE = "rating_nps"
    BUTTON = "button"
    LIST = "list"
    SENTIMENT_SCALE = "sentiment_scale_5"
    IMAGE = "image"
    UNKNOWN = "unknown"


class SurveyAnswerKind(StrEnum):
    TEXT = "text"
    RATING = "rating"
    HIDDEN = "hidden"
    SENTIMENT = "sentiment_rating"
    UNKNOWN = "unknown"


class SurveyActionKind(StrEnum):
    SHOW_QUESTION = "show_question"
    OPEN_BROWSER = "open_url_browser"
    OPEN_WEB_VIEW = "open_url_web_view"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class SurveyAction:
    """Follow-up questions or a link. Reading an action never opens it."""

    kind: SurveyActionKind
    raw_kind: str
    questions: tuple["SurveyQuestion", ...]
    url: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class SurveyReference:
    """The same survey can be offered by several distinct events."""

    robot_id: str = field(repr=False)
    event_id: str = field(repr=False)
    survey_id: str = field(repr=False)

    @override
    def __repr__(self) -> str:
        return "SurveyReference(<redacted>)"


@dataclass(frozen=True, slots=True)
class SurveyAnswer:
    """One answer with its actions in service order.

    Rating answers supply minimum and maximum. Text and sentiment answers
    supply value. Follow actions only when the user chooses this answer.
    """

    answer_id: str = field(repr=False)
    kind: SurveyAnswerKind
    raw_kind: str
    value: str | None = field(repr=False)
    value_id: str | None
    minimum: int | None
    maximum: int | None
    minimum_text: str | None = field(repr=False)
    maximum_text: str | None = field(repr=False)
    minimum_text_id: str | None
    maximum_text_id: str | None
    image_id: str | None = field(repr=False)
    actions: tuple[SurveyAction, ...]


@dataclass(frozen=True, slots=True)
class SurveyQuestion:
    """A top-level or follow-up question. Text IDs are localization keys."""

    question_id: str = field(repr=False)
    kind: SurveyQuestionKind
    raw_kind: str
    value: str = field(repr=False)
    value_id: str | None
    subtitle: str | None = field(repr=False)
    title_id: str | None
    subtitle_id: str | None
    image_id: str | None = field(repr=False)
    answers: tuple[SurveyAnswer, ...]


@dataclass(frozen=True, slots=True)
class Survey:
    reference: SurveyReference
    questions: tuple[SurveyQuestion, ...]


class _Payload(TypedDict, total=False):
    questions: list["_Question"]
    url: str


class _Action(TypedDict):
    action_type: str
    action_payload: _Payload


class _Answer(TypedDict):
    answer_id: str
    answer_type: str
    value: NotRequired[str]
    value_id: NotRequired[str]
    min_value: NotRequired[int]
    max_value: NotRequired[int]
    min_value_text: NotRequired[str]
    max_value_text: NotRequired[str]
    min_value_text_id: NotRequired[str]
    max_value_text_id: NotRequired[str]
    image_id: NotRequired[str]
    actions: NotRequired[list[_Action]]


class _Question(TypedDict):
    question_id: str
    question_type: str
    value: str
    value_id: NotRequired[str]
    subtitle: NotRequired[str]
    title_id: NotRequired[str]
    subtitle_id: NotRequired[str]
    image_id: NotRequired[str]
    answers: list[_Answer]


class SurveyRecord(TypedDict):
    survey_id: str
    event_id: NotRequired[str]
    questions: list[_Question]


def _action(row: _Action) -> SurveyAction:
    raw = row["action_type"]
    kind = (
        SurveyActionKind(raw)
        if raw in SurveyActionKind
        else SurveyActionKind.UNKNOWN
    )
    payload = row["action_payload"]
    questions = payload.get("questions", ())
    url = payload.get("url")
    if kind is SurveyActionKind.SHOW_QUESTION and not questions:
        raise ValueError("Expected follow-up questions")
    if (
        kind in (SurveyActionKind.OPEN_BROWSER, SurveyActionKind.OPEN_WEB_VIEW)
        and not url
    ):
        raise ValueError("Expected a survey action URL")
    return SurveyAction(
        kind=kind,
        raw_kind=raw,
        questions=tuple(_question(q) for q in questions),
        url=url,
    )


def _answer(row: _Answer) -> SurveyAnswer:
    raw = row["answer_type"]
    kind = (
        SurveyAnswerKind(raw)
        if raw in SurveyAnswerKind
        else SurveyAnswerKind.UNKNOWN
    )
    value = row.get("value")
    if (
        kind in (SurveyAnswerKind.TEXT, SurveyAnswerKind.SENTIMENT)
        and value is None
    ):
        raise TypeError("Expected a survey answer value")
    low = high = None
    if kind is SurveyAnswerKind.RATING:
        if "min_value" not in row or "max_value" not in row:
            raise TypeError("Missing survey rating bounds")
        low, high = row["min_value"], row["max_value"]
        if type(low) is not int or type(high) is not int:
            raise TypeError("Expected integer survey rating bounds")
    return SurveyAnswer(
        answer_id=row["answer_id"],
        raw_kind=raw,
        kind=kind,
        value=value,
        value_id=row.get("value_id"),
        minimum=low,
        maximum=high,
        minimum_text=row.get("min_value_text"),
        maximum_text=row.get("max_value_text"),
        minimum_text_id=row.get("min_value_text_id"),
        maximum_text_id=row.get("max_value_text_id"),
        image_id=row.get("image_id"),
        actions=tuple(_action(action) for action in row.get("actions", ())),
    )


def _question(row: _Question) -> SurveyQuestion:
    answers = row["answers"]
    if not answers:
        raise ValueError("Expected a nonempty survey answer array")
    raw = row["question_type"]
    return SurveyQuestion(
        question_id=row["question_id"],
        kind=SurveyQuestionKind(raw)
        if raw in SurveyQuestionKind
        else SurveyQuestionKind.UNKNOWN,
        raw_kind=raw,
        value=row["value"],
        value_id=row.get("value_id"),
        title_id=row.get("title_id"),
        subtitle=row.get("subtitle"),
        subtitle_id=row.get("subtitle_id"),
        image_id=row.get("image_id"),
        answers=tuple(_answer(answer) for answer in answers),
    )


def parse_survey(data: SurveyRecord, *, reference: SurveyReference) -> Survey:
    """Check the notification association and preserve question and answer order."""
    if data["survey_id"] != reference.survey_id:
        raise ValueError("Unexpected survey ID")
    if "event_id" in data and data["event_id"] != reference.event_id:
        raise ValueError("Survey belongs to another notification")
    return Survey(reference, tuple(_question(q) for q in data["questions"]))
