"""Shared Classic estimate values and unit conversion."""

from enum import StrEnum
from math import floor
from typing import Literal, TypedDict


class EstimateConfidence(StrEnum):
    GOOD = "GOOD_CONFIDENCE"
    PARTIAL = "PARTIAL_CONFIDENCE"
    POOR = "POOR_CONFIDENCE"


class DurationEstimate(TypedDict):
    unit: str
    estimate: int | float
    confidence: str


def estimate_confidence(row: DurationEstimate) -> EstimateConfidence | str:
    confidence = row["confidence"]
    return (
        EstimateConfidence(confidence)
        if confidence in EstimateConfidence
        else confidence
    )


def estimate_minutes(
    row: DurationEstimate, *, source: Literal["gateway", "map"]
) -> int | None:
    value = row["estimate"]
    if type(value) not in (int, float) or value < 0:
        raise ValueError("Expected a nonnegative cleaning estimate")
    # Classic rounds the value before conversion and omits zero estimates.
    rounded = floor(value + 0.5)
    if rounded == 0:
        return None
    match row["unit"]:
        case "minute" | "minutes":
            return rounded
        case "second" | "seconds":
            # Map tables use secondsToMinutes, the gateway uses roundedSecondsToMinutes.
            return (
                (rounded + 30) // 60 if source == "gateway" else rounded // 60
            )
        case "hour" | "hours":
            return rounded * 60
        case _ if source == "map":
            return None
        case _:
            raise ValueError("Unrecognized cleaning estimate unit")
