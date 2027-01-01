"""Classic smart maps."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import NotRequired, TypedDict, override

from .durations import (
    DurationEstimate,
    EstimateConfidence,
    estimate_confidence,
    estimate_minutes,
)
from .exceptions import AmbiguousTargetError
from .modes import (
    ObstacleSensitivity,
    OperatingMode,
    read_obstacle_sensitivities,
    read_operating_mode,
)
from .preferences import CleaningPreferences


def _outline(points: list[list[float]]) -> tuple[tuple[float, float], ...]:
    result: list[tuple[float, float]] = []
    for point in points:
        if len(point) != 2:
            raise ValueError("Expected a pair of polygon coordinates")
        x, y = point
        if type(x) not in (int, float) or type(y) not in (int, float):
            raise TypeError("Expected numeric polygon coordinates")
        result.append((x, y))
    return tuple(result)


def read_polygon_outlines(
    polygons: list[list[list[float]]],
) -> tuple[tuple[tuple[float, float], ...], ...]:
    return tuple(_outline(points) for points in polygons)


class AreaObstacleAvoidance(Enum):
    """Detection policy on a room or cleaning zone, independent of robot settings."""

    ALL_FEATURES = 0
    DOCKS_ONLY = 1
    DISABLED = 2


@dataclass(frozen=True, slots=True)
class AreaPolicy:
    """Reported map restrictions. An area override permits a disabled mode.

    Obstacle sensitivities describe the reported categories; None means absent.
    """

    obstacle_avoidance: AreaObstacleAvoidance | int
    disabled_modes: OperatingMode
    override_modes: OperatingMode
    obstacle_sensitivities: Mapping[str, ObstacleSensitivity] | None = field(
        default=None, hash=False
    )

    @property
    def mopping_allowed(self) -> bool:
        """Whether the area policy permits mopping, regardless of robot capability."""
        return self._allows(OperatingMode.MOPPING)

    @property
    def vacuuming_allowed(self) -> bool:
        return self._allows(OperatingMode.VACUUMING)

    def _allows(self, mode: OperatingMode) -> bool:
        return bool(self.override_modes & mode) or not (
            self.disabled_modes & mode
        )


class RoomType(StrEnum):
    """Room category recognized by the Classic map editor."""

    BASEMENT = "basement"
    BATHROOM = "bathroom"
    BEDROOM = "bedroom"
    BREAKFAST_ROOM = "breakfast_room"
    CLOSET = "closet"
    DEN = "den"
    DINING_ROOM = "dining_room"
    ENTRYWAY = "entryway"
    FAMILY_ROOM = "family_room"
    FOYER = "foyer"
    GARAGE = "garage"
    GUEST_BATHROOM = "guest_bathroom"
    GUEST_BEDROOM = "guest_bedroom"
    HALLWAY = "hallway"
    KITCHEN = "kitchen"
    LAUNDRY_ROOM = "laundry_room"
    LIVING_ROOM = "living_room"
    LOUNGE = "lounge"
    PRIMARY_BATHROOM = "primary_bathroom"
    PRIMARY_BEDROOM = "primary_bedroom"
    MEDIA_ROOM = "media_room"
    MUD_ROOM = "mud_room"
    OFFICE = "office"
    PANTRY = "pantry"
    PLAYROOM = "playroom"
    STORAGE_ROOM = "storage_room"
    STUDY = "study"
    SUN_ROOM = "sunRoom"
    WORKSHOP = "workshop"
    KIDS_ROOM = "kids_room"
    RECREATION_ROOM = "recreation_room"
    UNFINISHED_BASEMENT = "unfinished_basement"
    OUTSIDE = "outside"
    CUSTOM = "custom"
    UNSPECIFIED = "unspecified"
    UNKNOWN = "unknown"


class ZoneType(StrEnum):
    APPLIANCE = "appliance"
    BUILT_IN = "built_in"
    CHILDREN = "children"
    FLOORING = "flooring"
    FURNITURE = "furniture"
    PET = "pet"
    SEASONAL = "seasonal"
    OTHER = "other"
    UNSPECIFIED = "unspecified"


class ZoneExtent(StrEnum):
    """The part of a feature covered by a cleaning zone."""

    AROUND_BED = "around_bed"
    AROUND_SOFA = "around_sofa"
    AROUND_COFFEE_TABLE = "around_coffee_table"
    AROUND_DINING_TABLE = "around_dining_table"
    AROUND_TOILET = "around_toilet"
    AROUND_KITCHEN_ISLAND = "around_kitchen_island"
    AROUND_LITTER_BOX = "around_litter_box"
    AROUND_PET_BOWL = "around_pet_bowl"
    FRONT_OF_KITCHEN_COUNTER = "front_of_kitchen_counter"
    FRONT_OF_REFRIGERATOR = "front_of_refrigerator"
    FRONT_OF_OVEN = "front_of_oven"
    FRONT_OF_DISHWASHER = "front_of_dishwasher"
    RUG = "rug"
    AROUND_CHRISTMAS_TREE = "around_christmas_tree"
    UNSPECIFIED = "unspecified"


@dataclass(frozen=True, slots=True)
class ZoneDetails:
    category: ZoneType | str | None
    extent: ZoneExtent | str | None
    related_object_ids: tuple[str, ...] | None = field(
        default=None, repr=False
    )


@dataclass(frozen=True, slots=True)
class ObservedZone:
    """A detected area on one map revision, separate from saved cleaning targets."""

    zone_id: str = field(repr=False)
    extent: ZoneExtent | str | None
    confidence: int
    related_object_ids: tuple[str, ...] | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class MapVersion:
    map_id: str = field(repr=False)
    version_id: str = field(repr=False)

    @override
    def __repr__(self) -> str:
        return "MapVersion(<redacted>)"


@dataclass(frozen=True, slots=True)
class MapEstimate:
    """A single cleaning estimate from a Classic map table."""

    minutes: int
    confidence: EstimateConfidence


@dataclass(frozen=True, slots=True)
class SmartMap:
    """Active map version. Unreported associations and area lists are unknown.

    Estimate mappings include only areas with one usable estimate.
    Room and zone policies are indexed separately when explicitly reported.
    """

    version: MapVersion
    robot_ids: tuple[str, ...] | None = field(repr=False)
    rooms: Mapping[str, str] | None
    zones: Mapping[str, str] | None
    keep_out_zones: Mapping[str, str] | None = None
    name: str | None = None
    requested_robot_id: str | None = field(default=None, repr=False)
    user_map_version_id: str | None = field(default=None, repr=False)
    room_types: Mapping[str, RoomType | None] | None = None
    room_policies: Mapping[str, AreaPolicy] | None = None
    zone_policies: Mapping[str, AreaPolicy] | None = None
    zone_details: Mapping[str, ZoneDetails] | None = None
    observed_zones: tuple[ObservedZone, ...] | None = None
    keep_out_zone_types: Mapping[str, str | None] | None = None
    estimate: MapEstimate | None = None
    room_estimates: Mapping[str, MapEstimate] | None = None
    zone_estimates: Mapping[str, MapEstimate] | None = None
    state: str | None = None
    created_at: datetime | None = None
    merged_map_ids: tuple[str, ...] | None = field(default=None, repr=False)
    last_user_map_version_id: str | None = field(default=None, repr=False)
    has_header: bool = False
    reported_learning_percent: int | None = None
    shareability_type: int | None = None

    def room(
        self, name: str, *, preferences: CleaningPreferences | None = None
    ) -> "Room":
        """Select a room by its unique, exact name on this map."""
        return resolve_room((self,), name, floor=self, preferences=preferences)

    def zone(
        self, name: str, *, preferences: CleaningPreferences | None = None
    ) -> "Zone":
        """Select a cleaning zone by its unique, exact name on this map."""
        return resolve_zone((self,), name, floor=self, preferences=preferences)

    @override
    def __repr__(self) -> str:
        rooms = None if self.rooms is None else len(self.rooms)
        zones = None if self.zones is None else len(self.zones)
        return (
            f"SmartMap(state={self.state!r}, rooms={rooms}, zones={zones}, "
            f"reported_learning_percent={self.reported_learning_percent})"
        )

    @property
    def is_customized(self) -> bool:
        """Whether Classic found a map name or a user revision on the active version."""
        return bool(self.name or self.last_user_map_version_id)

    @property
    def adjusted_learning_percent(self) -> int:
        """Classic's display value. An absent header defaults to complete."""
        if self.is_customized:
            return 100
        if self.reported_learning_percent is None:
            return 0 if self.has_header else 100
        return min(self.reported_learning_percent, 100)

    @property
    def is_ready_for_setup(self) -> bool:
        """Classic offers setup for a fully learned map without a name."""
        return self.adjusted_learning_percent == 100 and not self.name

    def same_revision(self, other: "SmartMap") -> bool:
        """Compare full map records across requests by shared participants."""
        if self is other:
            return True
        if self.requested_robot_id == other.requested_robot_id:
            return self == other
        if self.version != other.version or not (
            self.matches_robot(other.requested_robot_id)
            and other.matches_robot(self.requested_robot_id)
        ):
            return False
        return self == replace(
            other, requested_robot_id=self.requested_robot_id
        )

    def matches_robot(self, robot_id: str | None) -> bool:
        """Match the request scope or any explicitly associated robot."""
        if robot_id is None:
            return self.requested_robot_id is None and self.robot_ids is None
        return self.requested_robot_id == robot_id or (
            self.robot_ids is not None and robot_id in self.robot_ids
        )


@dataclass(frozen=True, slots=True)
class Room:
    """A room selected by ID on a specific smart map."""

    smart_map: SmartMap = field(repr=False)
    area_id: str = field(repr=False)
    preferences: CleaningPreferences | None = field(default=None, kw_only=True)

    @property
    def name(self) -> str:
        if (
            not self.smart_map.rooms
            or self.area_id not in self.smart_map.rooms
        ):
            raise ValueError("Room missing from the selected map version")
        return self.smart_map.rooms[self.area_id]


@dataclass(frozen=True, slots=True)
class Zone:
    """A cleaning zone selected by ID on a specific smart map."""

    smart_map: SmartMap = field(repr=False)
    area_id: str = field(repr=False)
    preferences: CleaningPreferences | None = field(default=None, kw_only=True)

    @property
    def name(self) -> str:
        if (
            not self.smart_map.zones
            or self.area_id not in self.smart_map.zones
        ):
            raise ValueError("Zone missing from the selected map version")
        return self.smart_map.zones[self.area_id]


def _distinct_floors(
    smart_maps: Iterable[SmartMap], robot_id: str | None
) -> tuple[SmartMap, ...]:
    floors: list[SmartMap] = []
    for floor in smart_maps:
        for index, other in enumerate(floors):
            if floor.same_revision(other):
                if floor.requested_robot_id == robot_id:
                    floors[index] = floor
                break
        else:
            floors.append(floor)
    return tuple(floors)


def resolve_floor(
    smart_maps: Iterable[SmartMap],
    name: str,
    *,
    robot_id: str | None = None,
) -> SmartMap:
    """Return the floor with this exact name, optionally scoped to one robot.

    AmbiguousTargetError.candidates holds every matching SmartMap in input
    order. Pass one candidate explicitly or select a robot scope.
    """
    candidates = (
        floor
        for floor in smart_maps
        if name
        and floor.name == name
        and (robot_id is None or floor.matches_robot(robot_id))
    )
    matches = _distinct_floors(candidates, robot_id)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError("No floor matches the requested name")
    raise AmbiguousTargetError("floor", matches)


def _selected_floors(
    smart_maps: Iterable[SmartMap],
    *,
    floor: SmartMap | str | None,
    robot_id: str | None,
) -> tuple[SmartMap, ...]:
    if floor is None:
        candidates = (
            candidate
            for candidate in smart_maps
            if robot_id is None or candidate.matches_robot(robot_id)
        )
        return _distinct_floors(candidates, robot_id)
    if isinstance(floor, str):
        return (resolve_floor(smart_maps, floor, robot_id=robot_id),)
    if robot_id is not None and not floor.matches_robot(robot_id):
        raise ValueError("Floor does not match the selected robot")
    return (floor,)


def _named_area_keys(
    smart_maps: Iterable[SmartMap],
    name: str,
    *,
    floor: SmartMap | str | None,
    robot_id: str | None,
    rooms: bool,
) -> tuple[tuple[SmartMap, str], ...]:
    if not name:
        raise ValueError("Expected an area name")
    labels = "room" if rooms else "zone"
    matches: list[tuple[SmartMap, str]] = []
    for smart_map in _selected_floors(
        smart_maps, floor=floor, robot_id=robot_id
    ):
        areas = smart_map.rooms if rooms else smart_map.zones
        if areas is None:
            if floor is not None:
                raise ValueError(
                    f"{labels.title()} list unavailable for the selected floor"
                )
            raise ValueError(
                f"{labels.title()} list unavailable on a floor; select a floor"
            )
        matches.extend(
            (smart_map, key) for key, label in areas.items() if label == name
        )
    return tuple(matches)


def resolve_room(
    smart_maps: Iterable[SmartMap],
    name: str,
    *,
    floor: SmartMap | str | None = None,
    robot_id: str | None = None,
    preferences: CleaningPreferences | None = None,
) -> Room:
    """Return the room with this exact name on the selected robot or floor.

    Without a floor, a unique room name across the robot's floors resolves
    directly. Duplicate room names raise AmbiguousTargetError with every Room
    candidate, each linked to its floor, so the caller can require a floor or
    select by area ID. An explicit SmartMap floor is used without other maps.
    """
    matches = tuple(
        Room(smart_map, area_id, preferences=preferences)
        for smart_map, area_id in _named_area_keys(
            smart_maps,
            name,
            floor=floor,
            robot_id=robot_id,
            rooms=True,
        )
    )
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError("No room matches the requested name")
    raise AmbiguousTargetError("room", matches)


def resolve_zone(
    smart_maps: Iterable[SmartMap],
    name: str,
    *,
    floor: SmartMap | str | None = None,
    robot_id: str | None = None,
    preferences: CleaningPreferences | None = None,
) -> Zone:
    """Return the cleaning zone with this exact name on the robot or floor.

    Duplicate zone names raise AmbiguousTargetError with every Zone candidate.
    An explicit SmartMap floor is used without other maps.
    """
    matches = tuple(
        Zone(smart_map, area_id, preferences=preferences)
        for smart_map, area_id in _named_area_keys(
            smart_maps,
            name,
            floor=floor,
            robot_id=robot_id,
            rooms=False,
        )
    )
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError("No zone matches the requested name")
    raise AmbiguousTargetError("zone", matches)


def matching_map(
    smart_maps: Iterable[SmartMap],
    *,
    robot_id: str | None,
    map_id: str | None,
    map_version_id: str | None = None,
    user_map_version_id: str | None = None,
) -> SmartMap | None:
    """Resolve one unambiguous map using every supplied revision identifier."""
    if not map_id:
        return None
    candidates = (
        floor
        for floor in smart_maps
        if floor.version.map_id == map_id
        and (
            map_version_id is None
            or floor.version.version_id == map_version_id
        )
        and (
            user_map_version_id is None
            or floor.user_map_version_id == user_map_version_id
        )
        and floor.matches_robot(robot_id)
    )
    matches = _distinct_floors(candidates, robot_id)
    return matches[0] if len(matches) == 1 else None


class _NamedArea(TypedDict):
    id: str
    name: str


class RoomPolicyRecord(TypedDict):
    odoa_mode: int
    disabled_operating_modes: int
    override_operating_modes: int
    odoa_feats: NotRequired[dict[str, int]]


class _CleaningArea(_NamedArea, total=False):
    time_estimates: list[DurationEstimate]
    policies: RoomPolicyRecord


class MapRoomRecord(_CleaningArea, total=False):
    region_type: str


class ZoneFeatures(TypedDict, total=False):
    extent_type: str
    related_objects: list[str]


class _Zone(_CleaningArea, ZoneFeatures, total=False):
    zone_type: str


class _Quality(TypedDict):
    confidence: int


class _ObservedZone(ZoneFeatures):
    id: str
    quality: _Quality


class _KeepOutZone(_NamedArea, total=False):
    keepoutzone_type: str


class _MapHeader(TypedDict, total=False):
    name: str
    learning_percentage: int


class _ActiveVersion(TypedDict, total=False):
    pmap_id: str
    pmapv_id: str
    last_user_pmapv_id: str
    shareability: int


class MapDetailsRecord(TypedDict, total=False):
    map_header: _MapHeader
    active_pmapv: _ActiveVersion
    regions: list[MapRoomRecord]
    zones: list[_Zone]
    observed_zones: list[_ObservedZone]
    keepoutzones: list[_KeepOutZone]


class MapRecord(TypedDict):
    pmap_id: str
    active_pmapv_id: str
    state: NotRequired[str]
    create_time: NotRequired[int]
    merged_pmap_ids: NotRequired[list[str]]
    user_pmapv_id: NotRequired[str]
    robot_ids: NotRequired[list[str]]
    active_pmapv_details: NotRequired[MapDetailsRecord]
    time_estimates: NotRequired[list[DurationEstimate]]


def _map_estimate(rows: list[DurationEstimate] | None) -> MapEstimate | None:
    if rows is None:
        return None
    # Classic map tables have no selector for multiple estimate variants.
    if len(rows) != 1:
        return None
    row = rows[0]
    confidence = estimate_confidence(row)
    if not isinstance(confidence, EstimateConfidence):
        return None
    minutes = estimate_minutes(row, source="map")
    return None if minutes is None else MapEstimate(minutes, confidence)


def _area_estimates(
    areas: Sequence[_CleaningArea] | None,
) -> Mapping[str, MapEstimate] | None:
    if areas is None:
        return None
    result: dict[str, MapEstimate] = {}
    for area in areas:
        estimate = _map_estimate(area.get("time_estimates"))
        if estimate is not None:
            result[area["id"]] = estimate
    return MappingProxyType(result)


def _index_areas[Area: _NamedArea, Detail](
    areas: list[Area] | None, read_detail: Callable[[Area], Detail]
) -> tuple[Mapping[str, str] | None, Mapping[str, Detail] | None]:
    if areas is None:
        return None, None
    names: dict[str, str] = {}
    details: dict[str, Detail] = {}
    for area in areas:
        key = area["id"]
        if key in names:
            raise ValueError("Duplicate ID within a map area type")
        names[key] = area["name"]
        details[key] = read_detail(area)
    return MappingProxyType(names), MappingProxyType(details)


def _area_policies(
    areas: Sequence[_CleaningArea] | None,
) -> Mapping[str, AreaPolicy] | None:
    if areas is None:
        return None
    result: dict[str, AreaPolicy] = {}
    for area in areas:
        if "policies" not in area:
            continue
        policy = area["policies"]
        code = policy["odoa_mode"]
        if type(code) is not int:
            raise TypeError("Expected an integer area obstacle avoidance mode")
        disabled = read_operating_mode(policy["disabled_operating_modes"])
        overrides = read_operating_mode(policy["override_operating_modes"])
        if disabled is None or overrides is None:
            raise TypeError("Expected area operating mode masks")
        result[area["id"]] = AreaPolicy(
            AreaObstacleAvoidance(code)
            if code in AreaObstacleAvoidance
            else code,
            disabled,
            overrides,
            read_obstacle_sensitivities(policy.get("odoa_feats")),
        )
    return MappingProxyType(result)


def _room_type(room: MapRoomRecord) -> RoomType | None:
    category = room.get("region_type")
    if category is None:
        return None
    return RoomType(category) if category in RoomType else RoomType.UNKNOWN


def read_zone_extent(zone: ZoneFeatures) -> ZoneExtent | str | None:
    extent = zone.get("extent_type")
    return (
        ZoneExtent(extent)
        if extent is not None and extent in ZoneExtent
        else extent
    )


def _zone_details(zone: _Zone) -> ZoneDetails:
    category = zone.get("zone_type")
    return ZoneDetails(
        ZoneType(category)
        if category is not None and category in ZoneType
        else category,
        read_zone_extent(zone),
        read_ids(zone.get("related_objects")),
    )


def _observed_zones(
    details: MapDetailsRecord,
) -> tuple[ObservedZone, ...] | None:
    if "observed_zones" not in details:
        return None
    rows = details["observed_zones"]
    result: list[ObservedZone] = []
    for row in rows:
        if not row["id"]:
            raise ValueError("Missing observed zone ID")
        result.append(
            ObservedZone(
                zone_id=row["id"],
                extent=read_zone_extent(row),
                confidence=row["quality"]["confidence"],
                related_object_ids=read_ids(row.get("related_objects")),
            )
        )
    return tuple(result)


def read_ids(values: list[str] | None) -> tuple[str, ...] | None:
    if values is None:
        return None
    return tuple(values)


def parse_smart_maps(
    records: list[MapRecord], *, robot_id: str | None = None
) -> list[SmartMap]:
    """Read visible maps, including versions without active details."""

    maps: list[SmartMap] = []
    for row in records:
        details: MapDetailsRecord = row.get("active_pmapv_details", {})
        header = details.get("map_header")
        active: _ActiveVersion = details.get("active_pmapv", {})
        progress = (
            None if header is None else header.get("learning_percentage")
        )
        last_user = active.get("last_user_pmapv_id")
        shareability = active.get("shareability")
        if shareability is not None and type(shareability) is not int:
            raise TypeError("Expected an integer map shareability type")
        state = row.get("state")
        if progress is not None and type(progress) is not int:
            raise TypeError("Expected an integer map learning percentage")
        created = row.get("create_time")
        if created is not None and type(created) is not int:
            raise TypeError("Expected a map creation time in seconds")
        rooms, room_types = _index_areas(
            details.get("regions"),
            _room_type,
        )
        zones, zone_details = _index_areas(details.get("zones"), _zone_details)
        keep_out, keep_out_types = _index_areas(
            details.get("keepoutzones"),
            lambda zone: zone.get("keepoutzone_type"),
        )
        maps.append(
            SmartMap(
                version=MapVersion(row["pmap_id"], row["active_pmapv_id"]),
                robot_ids=read_ids(row.get("robot_ids")),
                requested_robot_id=robot_id,
                user_map_version_id=row.get("user_pmapv_id"),
                name=None if header is None else header.get("name"),
                state=state,
                created_at=None
                if created is None
                else datetime.fromtimestamp(created, UTC),
                merged_map_ids=read_ids(row.get("merged_pmap_ids")),
                last_user_map_version_id=last_user,
                has_header=header is not None,
                reported_learning_percent=progress,
                shareability_type=shareability,
                rooms=rooms,
                zones=zones,
                keep_out_zones=keep_out,
                room_types=room_types,
                room_policies=_area_policies(details.get("regions")),
                zone_policies=_area_policies(details.get("zones")),
                zone_details=zone_details,
                observed_zones=_observed_zones(details),
                keep_out_zone_types=keep_out_types,
                estimate=_map_estimate(row.get("time_estimates")),
                room_estimates=_area_estimates(details.get("regions")),
                zone_estimates=_area_estimates(details.get("zones")),
            )
        )
    return maps
