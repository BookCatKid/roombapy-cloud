"""Classic maintenance counters."""

from collections.abc import Iterable
from dataclasses import dataclass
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
    """Who may reset the counter in Classic, not a last-service audit log."""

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
    """One robot's part counter in the reported unit, with a UTC update time.

    used and remaining are independent readings. None means unreported.
    reported_minutes_remaining keeps the separate legacy minutes reading.
    It never fills a missing remaining count. updated_at does not establish
    when the part was last serviced.
    """

    robot_id: str
    part_id: str
    category: PartCategory | str | None
    unit: PartUnit | str
    used: int | None
    remaining: int | None
    updated_at: datetime | None
    counter: int
    reset_by: PartResetBy | str | None = None
    reported_minutes_remaining: int | None = None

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
    """Localized Classic catalog entry, optionally joined to its counter.

    Text IDs are localization references, not translated labels. skus keeps
    catalog order and duplicates. None means the entry supplied no SKUs.
    """

    part_id: str
    name: str
    image: str
    guide_url: str
    cleaning_interval: str | None
    replacement_interval: str | None
    life: PartLife | None = None
    location: PartLocation = PartLocation.ROBOT
    skus: tuple[str, ...] | None = None
    buy_url: str | None = None
    health_image: str | None = None
    health_description_id: str | None = None
    name_id: str | None = None
    cleaning_interval_id: str | None = None
    replacement_interval_id: str | None = None


@dataclass(frozen=True, slots=True)
class PartsCatalog:
    """Catalog for one product. buy_parts_url is independent of part links."""

    parts: tuple[MaintenancePart, ...]
    buy_parts_url: str | None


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
    part_category: str | None
    image: str
    guide_url: str
    clean_interval: str | None
    replace_interval: str | None
    sku: str | None
    buy_url: str | None
    robot_health_image: str | None
    robot_health_description_id: str | None
    part_name_id: str | None
    clean_interval_text_id: str | None
    replace_interval_text_id: str | None


class MaintenanceCatalog(TypedDict):
    parts: list[MaintenanceCatalogPart]
    buyPartsUrl: NotRequired[str | None]


def _catalog_link(value: str | None) -> str | None:
    return None if value in ("", "TBD") else value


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
        guide = _catalog_link(row.get("guide_url"))
        if not part_id or not name or not image or not guide:
            continue
        sku = row.get("sku")
        result.append(
            MaintenancePart(
                part_id=part_id,
                name=name,
                image=image,
                guide_url=guide,
                cleaning_interval=row.get("clean_interval"),
                replacement_interval=row.get("replace_interval"),
                skus=tuple(sku.split(",")) if sku else None,
                buy_url=_catalog_link(row.get("buy_url")),
                health_image=row.get("robot_health_image"),
                health_description_id=row.get("robot_health_description_id"),
                name_id=row.get("part_name_id"),
                cleaning_interval_id=row.get("clean_interval_text_id"),
                replacement_interval_id=row.get("replace_interval_text_id"),
                life=by_id.get(part_id),
                location=PartLocation.DOCK
                if row.get("part_category") == "dock"
                else PartLocation.ROBOT,
            )
        )
    return result


def parse_parts_catalog(
    data: MaintenanceCatalog,
    *,
    robot_id: str,
    counters: Iterable[PartLife] = (),
) -> PartsCatalog:
    return PartsCatalog(
        tuple(
            parse_maintenance_parts(data, robot_id=robot_id, counters=counters)
        ),
        _catalog_link(data.get("buyPartsUrl")),
    )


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
                reported_minutes_remaining=part.get("minutes_remaining"),
                updated_at=None
                if updated is None
                else datetime.fromtimestamp(updated, UTC),
            )
        )
    return counters
