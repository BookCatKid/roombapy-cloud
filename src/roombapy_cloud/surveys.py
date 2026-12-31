"""Read-only surveys referenced by Classic notifications."""

from dataclasses import dataclass, field
from typing import NotRequired, TypedDict


@dataclass(frozen=True, slots=True, repr=False)
class SurveyReference:
    """The same survey can be offered by several distinct events."""

    robot_id: str
    event_id: str
    survey_id: str


@dataclass(frozen=True, slots=True)
class SurveyAnswer:
    """One available answer or a numeric rating range."""

    answer_id: str = field(repr=False)
    kind: str
    value: str | None = field(repr=False)
    value_id: str | None
    minimum: int | None
    maximum: int | None
    minimum_text: str | None = field(repr=False)
    maximum_text: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class SurveyQuestion:
    question_id: str = field(repr=False)
    kind: str
    value: str = field(repr=False)
    value_id: str | None
    subtitle: str | None = field(repr=False)
    answers: tuple[SurveyAnswer, ...]


@dataclass(frozen=True, slots=True)
class Survey:
    reference: SurveyReference
    questions: tuple[SurveyQuestion, ...]


class _Answer(TypedDict):
    answer_id: str
    answer_type: str
    value: NotRequired[str]
    value_id: NotRequired[str]
    min_value: NotRequired[int]
    max_value: NotRequired[int]
    min_value_text: NotRequired[str]
    max_value_text: NotRequired[str]


class _Question(TypedDict):
    question_id: str
    question_type: str
    value: str
    value_id: NotRequired[str]
    subtitle: NotRequired[str]
    answers: list[_Answer]


class SurveyRecord(TypedDict):
    survey_id: str
    event_id: NotRequired[str]
    questions: list[_Question]


def _answer(row: _Answer) -> SurveyAnswer:
    kind = row["answer_type"]
    value = row.get("value")
    if kind in ("text", "sentiment_rating") and value is None:
        raise TypeError("Expected a survey answer value")
    low = high = None
    if kind == "rating":
        if "min_value" not in row or "max_value" not in row:
            raise TypeError("Missing survey rating bounds")
        low, high = row["min_value"], row["max_value"]
        if type(low) is not int or type(high) is not int:
            raise TypeError("Expected integer survey rating bounds")
    return SurveyAnswer(
        answer_id=row["answer_id"],
        kind=kind,
        value=value,
        value_id=row.get("value_id"),
        minimum=low,
        maximum=high,
        minimum_text=row.get("min_value_text"),
        maximum_text=row.get("max_value_text"),
    )


def parse_survey(data: SurveyRecord, *, reference: SurveyReference) -> Survey:
    """Check the notification association and preserve question and answer order."""
    if data["survey_id"] != reference.survey_id:
        raise ValueError("Unexpected survey ID")
    if "event_id" in data and data["event_id"] != reference.event_id:
        raise ValueError("Survey belongs to another notification")
    questions: list[SurveyQuestion] = []
    for row in data["questions"]:
        answers = row["answers"]
        if not answers:
            raise ValueError("Expected a nonempty survey answer array")
        questions.append(
            SurveyQuestion(
                question_id=row["question_id"],
                kind=row["question_type"],
                value=row["value"],
                value_id=row.get("value_id"),
                subtitle=row.get("subtitle"),
                answers=tuple(_answer(answer) for answer in answers),
            )
        )
    return Survey(reference, tuple(questions))
