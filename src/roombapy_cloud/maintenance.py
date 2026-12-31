"""Classic maintenance counters."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import NotRequired, TypedDict


class PartHealth(StrEnum):
    UPDATING = "updating"
    EXCELLENT = "excellent"
    GOOD = "good"
    ALERT = "alert"


class PartCategory(StrEnum):
    REPLACEMENT = "replacement"
    MAINTENANCE = "maintenance"


class PartLocation(StrEnum):
    """Where Classic groups a catalog part, independent of its service counter."""

    ROBOT = "robot"
    DOCK = "dock"


class PartResetBy(StrEnum):
    USER = "user"
    CLOUD = "cloud"


class PartUnit(StrEnum):
    MINUTES = "minutes"
    FEET = "feet"
    MISSIONS = "missions"
    COMBO_MISSIONS = "combo_missions"
    EVACUATIONS = "evacs"
    BATTERY = "battery"
    PAD_WASHES = "pad_washes_used"


def estimated_distance_feet(area_sqft: int | None) -> float | None:
    """Classic estimates travel using a fixed 0.561-foot cleaning width."""
    return None if area_sqft is None else area_sqft * 1000 / 561


@dataclass(frozen=True, slots=True)
class MaintenanceThreshold:
    """A legacy maintenance category limit in minutes or feet."""

    category_id: str
    unit: PartUnit
    limit: int


class _Category(TypedDict):
    categoryId: str
    threshold: NotRequired[int]
    thresholdUnit: NotRequired[str]


class MaintenanceThresholdReport(TypedDict):
    maintenance: list[_Category] | None


def parse_maintenance_thresholds(
    data: MaintenanceThresholdReport,
) -> list[MaintenanceThreshold]:
    """Read usable thresholds from a Classic V1 maintenance response."""
    rows = data["maintenance"]
    if rows is None:
        return []
    result: list[MaintenanceThreshold] = []
    for row in rows:
        category = row["categoryId"]
        limit = row.get("threshold")
        if limit is None:
            continue
        if type(limit) is not int:
            raise TypeError("Expected an integer maintenance threshold")
        if limit <= 0:
            continue
        match row.get("thresholdUnit"):
            case "Runtime":
                unit = PartUnit.MINUTES
                limit *= 60
            case "Distance":
                unit = PartUnit.FEET
            case _:
                continue
        result.append(MaintenanceThreshold(category, unit, limit))
    return result


@dataclass(frozen=True, slots=True)
class PartLife:
    """One robot's part counter in the reported unit, with a UTC update time."""

    robot_id: str = field(repr=False)
    part_id: str
    category: PartCategory | str | None
    unit: PartUnit | str
    used: int | None
    remaining: int | None
    updated_at: datetime | None
    counter: int
    reset_by: PartResetBy | str | None = None

    @property
    def user_resettable(self) -> bool | None:
        """Classic defaults to user reset when the reset source is omitted."""
        if self.reset_by is None or self.reset_by == PartResetBy.USER:
            return True
        if self.reset_by == PartResetBy.CLOUD:
            return False
        return None

    @property
    def health(self) -> PartHealth:
        """Classic part status, independent of the optional remaining count."""
        if self.counter == -1:
            return PartHealth.UPDATING
        if self.counter <= 50:
            return PartHealth.EXCELLENT
        if self.counter <= 75:
            return PartHealth.GOOD
        return PartHealth.ALERT

    @property
    def is_critical(self) -> bool:
        """The app flags critical parts at 75, one step before the part alert."""
        return self.counter >= 75


@dataclass(frozen=True, slots=True)
class MaintenancePart:
    """Localized Classic catalog entry with service intervals in the original text."""

    part_id: str
    name: str
    image: str
    guide_url: str
    cleaning_interval: str | None
    replacement_interval: str | None
    life: PartLife | None = None
    location: PartLocation = PartLocation.ROBOT


@dataclass(frozen=True, slots=True)
class MaintenanceAlert:
    """One critical counter and every matching localized catalog entry.

    The name and location are available when all matches agree on them.
    A missing catalog leaves parts empty and the counter intact.
    """

    life: PartLife
    parts: tuple[MaintenancePart, ...]

    @property
    def name(self) -> str | None:
        names = {part.name for part in self.parts}
        return names.pop() if len(names) == 1 else None

    @property
    def location(self) -> PartLocation | None:
        locations = {part.location for part in self.parts}
        return locations.pop() if len(locations) == 1 else None


class MaintenanceCatalogPart(TypedDict, total=False):
    part_id: str
    part_name: str
    part_category: str
    image: str
    guide_url: str
    clean_interval: str
    replace_interval: str


class MaintenanceCatalog(TypedDict):
    parts: list[MaintenanceCatalogPart]


def parse_maintenance_parts(
    data: MaintenanceCatalog,
    *,
    robot_id: str,
    counters: Iterable[PartLife] = (),
) -> list[MaintenancePart]:
    """Read V2 catalog order and match the first counter for each part ID."""
    rows = data["parts"]
    by_id: dict[str, PartLife] = {}
    for counter in counters:
        if counter.robot_id != robot_id:
            raise ValueError("Part counters belong to a different robot")
        by_id.setdefault(counter.part_id, counter)
    result: list[MaintenancePart] = []
    for row in rows:
        part_id = row.get("part_id")
        name = row.get("part_name")
        image = row.get("image")
        guide = row.get("guide_url")
        if not part_id or not name or not image or not guide or guide == "TBD":
            continue
        clean = row.get("clean_interval")
        replace = row.get("replace_interval")
        result.append(
            MaintenancePart(
                part_id=part_id,
                name=name,
                image=image,
                guide_url=guide,
                cleaning_interval=clean,
                replacement_interval=replace,
                life=by_id.get(part_id),
                location=PartLocation.DOCK
                if row.get("part_category") == "dock"
                else PartLocation.ROBOT,
            )
        )
    return result


class PartCounterRecord(TypedDict):
    part_id: str
    counter: int
    counter_category: NotRequired[str]
    reset_by: NotRequired[str]
    count_type: str
    count_used: NotRequired[int | None]
    count_remaining: NotRequired[int | None]
    minutes_remaining: NotRequired[int | None]
    last_updated_ts: NotRequired[int | None]


class PartsResponse(TypedDict):
    robot_id: NotRequired[str]
    parts: list[PartCounterRecord]


def parse_part_life(
    response: PartsResponse, *, robot_id: str | None = None
) -> list[PartLife]:
    """Read the counters in a decoded Classic parts response."""
    if "robot_id" in response:
        if robot_id is not None and response["robot_id"] != robot_id:
            raise ValueError("Part counters belong to a different robot")
        robot_id = response["robot_id"]
    elif robot_id is None:
        raise ValueError("Missing robot ID for part counters")
    counters: list[PartLife] = []
    for part in response["parts"]:
        if type(part["counter"]) is not int:
            raise TypeError("Expected an integer part counter")
        unit = part["count_type"]
        category = part.get("counter_category")
        reset_by = part.get("reset_by")
        updated = part.get("last_updated_ts")
        counters.append(
            PartLife(
                robot_id=robot_id,
                part_id=part["part_id"],
                category=PartCategory(category)
                if category is not None and category in PartCategory
                else category,
                unit=PartUnit(unit) if unit in PartUnit else unit,
                counter=part["counter"],
                reset_by=PartResetBy(reset_by)
                if reset_by is not None and reset_by in PartResetBy
                else reset_by,
                used=part.get("count_used"),
                remaining=part.get("count_remaining"),
                updated_at=None
                if updated is None
                else datetime.fromtimestamp(updated, UTC),
            )
        )
    return counters
