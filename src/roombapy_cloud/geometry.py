"""Versioned Classic spatial maps in the robot's map coordinate system."""

from collections.abc import Iterator, Mapping, Sized
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntFlag, StrEnum
from math import fsum, isfinite
from sys import float_info
from types import MappingProxyType
from typing import Literal, NotRequired, TypedDict, override

from .maps import (
    MapVersion,
    ZoneExtent,
    ZoneFeatures,
    read_ids,
    read_zone_extent,
)


def _count(items: Sized | None) -> int | None:
    return None if items is None else len(items)


@dataclass(frozen=True, slots=True)
class MapPoint:
    """One point in metres in the map's original axes, before display rotation."""

    x: float
    y: float

    @override
    def __repr__(self) -> str:
        return "MapPoint(<redacted>)"


@dataclass(frozen=True, slots=True)
class MapPose:
    """Position and orientation in radians within a map revision."""

    position: MapPoint
    orientation_rad: float

    @override
    def __repr__(self) -> str:
        return "MapPose(<redacted>)"


def _ring_area(ring: tuple[MapPoint, ...]) -> float:
    # Translate to a local origin before summing the signed triangle areas.
    origin = ring[0]
    twice_area = fsum(
        (ring[i].x - origin.x) * (ring[i + 1].y - origin.y)
        - (ring[i].y - origin.y) * (ring[i + 1].x - origin.x)
        for i in range(1, len(ring) - 1)
    )
    return abs(twice_area) / 2


def _on_edge(ax: float, ay: float, bx: float, by: float, cross: float) -> bool:
    # Classic checks both squared line distance and angular collinearity.
    epsilon = float_info.epsilon
    if not (
        min(ax, bx) <= epsilon
        and max(ax, bx) >= -epsilon
        and min(ay, by) <= epsilon
        and max(ay, by) >= -epsilon
    ):
        return False
    length_sq = (bx - ax) * (bx - ax) + (by - ay) * (by - ay)
    distance_product = (ax * ax + ay * ay) * (bx * bx + by * by)
    return cross * cross <= epsilon * min(length_sq, distance_product)


@dataclass(frozen=True, slots=True)
class MapPolygon:
    """Ordered rings with the repeated closing vertex removed."""

    outlines: tuple[tuple[MapPoint, ...], ...]
    name: str | None

    @override
    def __repr__(self) -> str:
        vertices = sum(map(len, self.outlines))
        holes = len(self.outlines) - 1
        return f"MapPolygon(vertices={vertices}, holes={holes})"

    @property
    def area(self) -> float:
        """Planar area in squared map units, excluding interior rings."""
        outer, *holes = self.outlines
        return _ring_area(outer) - fsum(_ring_area(ring) for ring in holes)

    def contains(self, point: MapPoint) -> bool:
        """Test the polygon interior, excluding edges and holes."""
        inside = False
        for ring in self.outlines:
            ax, ay = ring[-1].x - point.x, ring[-1].y - point.y
            for vertex in ring:
                bx, by = vertex.x - point.x, vertex.y - point.y
                cross = ax * by - ay * bx
                if _on_edge(ax, ay, bx, by, cross):
                    return False
                # Count rightward ray crossings, including just one end of an edge.
                if (ay > 0) != (by > 0) and (cross > 0) == (by > ay):
                    inside = not inside
                ax, ay = bx, by
        return inside


@dataclass(frozen=True, slots=True)
class MapHazard:
    """One reported hazard and its detection event on this revision."""

    hazard_id: str = field(repr=False)
    event_id: str = field(repr=False)
    polygon: MapPolygon


@dataclass(frozen=True, slots=True)
class AddedSpace:
    """Space reported by Classic on this revision.

    A new room uses its full outline. An existing room includes only
    the added polygons reported in the change log.
    """

    room_id: str = field(repr=False)
    is_new_room: bool
    polygons: tuple[MapPolygon, ...]


class DebrisType(StrEnum):
    DRY_DEBRIS = "dry_debris"


@dataclass(frozen=True, slots=True)
class DebrisClassification:
    """Reported classification and its score from 0 to 100."""

    kind: DebrisType
    score: int


@dataclass(frozen=True, slots=True)
class VisualDebris:
    """One visual detection, independent of dirt sensor samples."""

    detection_id: str = field(repr=False)
    polygon: MapPolygon
    classifications: tuple[DebrisClassification, ...]


class EscapeEventType(StrEnum):
    BRUSH_STALL = "brush_stall_detected"
    SIDE_BRUSH_STALL = "side_brush_stall_detected"
    STASIS = "stasis_detected"
    WHEEL_DROPPED = "wheel_dropped"
    START_STUCK = "start_stuck"
    START_EVADE = "start_evade"


@dataclass(frozen=True, slots=True)
class MapEscapeEvent:
    """A mapped event with no implied timestamp or mission outcome."""

    kind: EscapeEventType | str
    pose: MapPose = field(repr=False)


class CoverageMode(IntFlag):
    """Operations recorded on a coverage polygon. Unknown bits are retained."""

    TRAVELING = 1
    VACUUMING = 2
    MOPPING = 4
    TRAINING = 8
    MONITORING = 16


@dataclass(frozen=True, slots=True)
class MapCoverage:
    """One set of covered polygons. Older reports omit the mode."""

    mode: CoverageMode | None
    polygons: tuple[MapPolygon, ...]

    @override
    def __repr__(self) -> str:
        return (
            f"MapCoverage(mode={self.mode!r}, polygons={len(self.polygons)})"
        )


@dataclass(frozen=True, slots=True)
class MapPointLayer:
    """Samples and the width and height of each sample in map coordinates."""

    points: tuple[MapPoint, ...]
    point_width: float
    point_height: float

    @override
    def __repr__(self) -> str:
        return (
            f"MapPointLayer(points={len(self.points)}, "
            f"point_width={self.point_width}, point_height={self.point_height})"
        )


class FloorType(StrEnum):
    AREA_RUG = "area_rug"
    CARPET = "carpet"
    CONCRETE = "concrete"
    LINOLEUM_OR_PLASTIC = "linoleum_or_plastic"
    MAT = "mat"
    OTHER = "other"
    RUBBER = "rubber"
    STAIR_COVERS = "stair_covers"
    STRAW_OR_TATAMI = "straw_or_tatami"
    TILE = "tile"
    WOOD_OR_PARQUET = "wood_or_parquet"
    UNSPECIFIED = "unspecified"


@dataclass(frozen=True, slots=True)
class FloorSurface:
    """Polygons reported together for one floor material."""

    floor_type: FloorType | str
    polygons: tuple[MapPolygon, ...]

    @override
    def __repr__(self) -> str:
        return (
            f"FloorSurface(floor_type={self.floor_type!r}, "
            f"polygons={len(self.polygons)})"
        )


class MapObjectType(StrEnum):
    BED = "bed"
    SOFA = "sofa"
    CARPET = "floor/carpet"
    KITCHEN_CABINET = "cabinet/kitchen"
    DINING_TABLE = "table/dining"
    UNSPECIFIED = "unspecified"


@dataclass(frozen=True, slots=True)
class MapObject(MapPolygon):
    """An object inferred in a room of this revision."""

    object_type: MapObjectType | str
    room_id: str
    room: MapPolygon

    @override
    def __repr__(self) -> str:
        return (
            f"MapObject(object_type={self.object_type!r}, "
            f"polygon={MapPolygon.__repr__(self)})"
        )


@dataclass(frozen=True, slots=True)
class MapZone(MapPolygon):
    """Zone outline and linked objects. An unresolved ID maps to None."""

    extent: ZoneExtent | str | None
    related_objects: Mapping[str, MapObject | None] | None

    @override
    def __repr__(self) -> str:
        return (
            f"MapZone(extent={self.extent!r}, "
            f"polygon={MapPolygon.__repr__(self)})"
        )


@dataclass(frozen=True, slots=True)
class MapDoor:
    """A doorway between two rooms on the same map revision."""

    room_ids: tuple[str, str]
    points: tuple[MapPoint, ...]

    @override
    def __repr__(self) -> str:
        return f"MapDoor(points={len(self.points)})"


@dataclass(frozen=True, slots=True)
class MapFloor:
    """Saved floor geometry for one map revision, independent of a run."""

    robot_id: str = field(repr=False)
    version: MapVersion
    format_version: str
    resolution: float
    rooms: Mapping[str, MapPolygon]
    borders: Mapping[str, MapPolygon] | None
    objects: Mapping[str, MapObject] | None
    zones: Mapping[str, MapZone] | None
    keep_out_zones: Mapping[str, MapPolygon] | None
    observed_zones: Mapping[str, MapZone] | None
    doors: Mapping[str, MapDoor] | None
    robot_orientation_rad: float | None
    user_orientation_rad: float | None
    floor_types: tuple[FloorSurface, ...] | None
    aggregate_floor_types: tuple[FloorSurface, ...] | None

    @override
    def __repr__(self) -> str:
        return (
            f"MapFloor(format_version={self.format_version!r}, "
            f"resolution={self.resolution}, rooms={len(self.rooms)}, "
            f"zones={_count(self.zones)}, doors={_count(self.doors)})"
        )


@dataclass(frozen=True, slots=True)
class MapRunLayers:
    """Layers recorded in one UMF snapshot for its header mission.

    mission_id and mission_number identify the run that produced these layers
    when the server reports them in map_header. created_at is create_time.
    These layers are not attributed to another run that shares the revision.
    coverage holds the cleaned footprint; clutter holds obstacle regions.
    Dirt samples (including multipass_dirt), hazards, escape events, ride-up
    poses and dock, start and end poses remain separate run layers.
    """

    mission_id: str | None = field(repr=False)
    mission_number: int | None
    created_at: datetime | None
    coverage: tuple[MapCoverage, ...] | None
    coverage_points: MapPointLayer | None
    dirt_points: MapPointLayer | None
    multipass_dirt_points: MapPointLayer | None
    clutter: tuple[MapPolygon, ...] | None
    hazards: tuple[MapHazard, ...] | None
    visual_debris: tuple[VisualDebris, ...] | None
    added_spaces: tuple[AddedSpace, ...] | None
    escape_events: tuple[MapEscapeEvent, ...] | None
    ride_up_poses: tuple[MapPose, ...] | None
    frontiers: tuple[tuple[MapPoint, ...], ...] | None
    dock_poses: tuple[MapPose, ...] | None
    start_poses: tuple[MapPose, ...] | None
    end_poses: tuple[MapPose, ...] | None

    @override
    def __repr__(self) -> str:
        return (
            f"MapRunLayers(mission_number={self.mission_number}, "
            f"coverage={_count(self.coverage)}, "
            f"escape_events={_count(self.escape_events)}, "
            f"hazards={_count(self.hazards)}, clutter={_count(self.clutter)}, "
            f"visual_debris={_count(self.visual_debris)}, "
            f"added_spaces={_count(self.added_spaces)})"
        )


@dataclass(frozen=True, slots=True)
class MapGeometry:
    """Geometry keyed by object ID within one robot's map revision.

    Missing collections are unknown. Detected zones are separate from saved
    cleaning targets. Coordinates are metres in the original map axes; pose
    orientations are radians. resolution preserves the UMF map_header value.
    floor_types and aggregate_floor_types are independent reports.
    Unmarked areas have no inferred material. Coverage uses the mode-specific
    polygons when present. Coverage and dirt samples are independent layers.
    mission_id, mission_number and created_at preserve map_header provenance.
    Use floor for saved structure and run_layers for snapshot overlays.
    """

    robot_id: str = field(repr=False)
    version: MapVersion
    format_version: str
    resolution: float
    rooms: Mapping[str, MapPolygon]
    borders: Mapping[str, MapPolygon] | None
    objects: Mapping[str, MapObject] | None
    zones: Mapping[str, MapZone] | None
    keep_out_zones: Mapping[str, MapPolygon] | None
    observed_zones: Mapping[str, MapZone] | None
    doors: Mapping[str, MapDoor] | None
    robot_orientation_rad: float | None
    user_orientation_rad: float | None
    dock_poses: tuple[MapPose, ...] | None
    start_poses: tuple[MapPose, ...] | None
    end_poses: tuple[MapPose, ...] | None
    coverage: tuple[MapCoverage, ...] | None
    coverage_points: MapPointLayer | None
    dirt_points: MapPointLayer | None
    multipass_dirt_points: MapPointLayer | None
    clutter: tuple[MapPolygon, ...] | None
    hazards: tuple[MapHazard, ...] | None
    visual_debris: tuple[VisualDebris, ...] | None
    added_spaces: tuple[AddedSpace, ...] | None
    escape_events: tuple[MapEscapeEvent, ...] | None
    ride_up_poses: tuple[MapPose, ...] | None
    frontiers: tuple[tuple[MapPoint, ...], ...] | None
    floor_types: tuple[FloorSurface, ...] | None
    aggregate_floor_types: tuple[FloorSurface, ...] | None
    mission_id: str | None = field(default=None, repr=False)
    mission_number: int | None = None
    created_at: datetime | None = None

    @override
    def __repr__(self) -> str:
        return (
            f"MapGeometry(mission_number={self.mission_number}, "
            f"created_at={self.created_at!r}, rooms={len(self.rooms)}, "
            f"escape_events={_count(self.escape_events)}, "
            f"hazards={_count(self.hazards)}, clutter={_count(self.clutter)})"
        )

    def rooms_at(self, point: MapPoint) -> Mapping[str, MapPolygon]:
        """Return all room interiors containing a point on this revision."""
        return MappingProxyType(
            {
                key: room
                for key, room in self.rooms.items()
                if room.contains(point)
            }
        )

    @property
    def floor(self) -> MapFloor:
        """Return saved floor geometry without mission-day layers."""
        return MapFloor(
            robot_id=self.robot_id,
            version=self.version,
            format_version=self.format_version,
            resolution=self.resolution,
            rooms=self.rooms,
            borders=self.borders,
            objects=self.objects,
            zones=self.zones,
            keep_out_zones=self.keep_out_zones,
            observed_zones=self.observed_zones,
            doors=self.doors,
            robot_orientation_rad=self.robot_orientation_rad,
            user_orientation_rad=self.user_orientation_rad,
            floor_types=self.floor_types,
            aggregate_floor_types=self.aggregate_floor_types,
        )

    @property
    def run_layers(self) -> MapRunLayers:
        """Return the UMF snapshot's mission-day layers and provenance."""
        return MapRunLayers(
            mission_id=self.mission_id,
            mission_number=self.mission_number,
            created_at=self.created_at,
            coverage=self.coverage,
            coverage_points=self.coverage_points,
            dirt_points=self.dirt_points,
            multipass_dirt_points=self.multipass_dirt_points,
            clutter=self.clutter,
            hazards=self.hazards,
            visual_debris=self.visual_debris,
            added_spaces=self.added_spaces,
            escape_events=self.escape_events,
            ride_up_poses=self.ride_up_poses,
            frontiers=self.frontiers,
            dock_poses=self.dock_poses,
            start_poses=self.start_poses,
            end_poses=self.end_poses,
        )


class _Header(TypedDict):
    id: str
    version: str
    resolution: float
    robot_orientation_rad: NotRequired[float]
    user_orientation_rad: NotRequired[float]
    create_time: NotRequired[float]
    mission_id: NotRequired[str]
    nmssn: NotRequired[int]


class _Point(TypedDict):
    id: str
    coordinates: list[float]


class _Pose(_Point):
    ori_rad: float


class _SinglePose(TypedDict):
    type: Literal["pose"]
    id: str


class _MultiplePoses(TypedDict):
    type: Literal["multipose"]
    ids: list[str]


class _PoseGroup(TypedDict):
    geometry: _SinglePose | _MultiplePoses


class _TypedPoses(TypedDict, total=False):
    dock_poses: _PoseGroup
    start_pose: _PoseGroup
    end_pose: _PoseGroup


class _Geometry[T](TypedDict):
    type: str
    ids: list[T]


class _Polygon(TypedDict):
    id: str
    geometry: _Geometry[list[str]]
    name: NotRequired[str]


class _Object(_Polygon):
    object_type: str
    region_id: str


class _Zone(_Polygon, ZoneFeatures):
    pass


class _Door(TypedDict):
    id: str
    geometry: _Geometry[str]
    region1: str
    region2: str


type _Rings = list[list[list[float]]]
type _MultiPolygon = list[_Rings]


class SurfaceFields(TypedDict):
    floor_type: str
    coordinates: _MultiPolygon


class FloorGeometry(TypedDict):
    type: Literal["floor_type_multipolygon2d"]
    list: list[SurfaceFields]


class _ModeCoverage(TypedDict):
    operatingMode: int
    coordinates: _MultiPolygon


class ModeGeometry(TypedDict):
    type: Literal["operatingMode_multipolygon2d"]
    list: list[_ModeCoverage]


class _PolygonGeometry(TypedDict):
    type: Literal["multipolygon2d"]
    coordinates: _MultiPolygon


class PointGeometry(TypedDict):
    type: Literal["multipoint2d"]
    coordinates: list[list[float]]
    point_area: list[float]


class _FrontierGeometry(TypedDict):
    type: Literal["multilinestring"]
    ids: list[list[str]]


class _InlinePolygon(TypedDict):
    type: str
    coordinates: _Rings


class HazardFields(TypedDict):
    id: str
    ml_event_id: str
    geometry: _InlinePolygon


class _Classification(TypedDict):
    type: str
    score: int


class _Detection(TypedDict):
    id: str
    geometry: _InlinePolygon
    classifications: list[_Classification]


class EscapeFields(TypedDict):
    event: str
    pose: list[float]


class _EscapeGeometry(TypedDict):
    type: Literal["pose2dconcise_event"]
    list: list[EscapeFields]


class _RideUpGeometry(TypedDict):
    type: Literal["pose2d_concise"]
    list: list[list[float]]


type _LayerGeometry = (
    _EscapeGeometry
    | _RideUpGeometry
    | FloorGeometry
    | ModeGeometry
    | _PolygonGeometry
    | PointGeometry
    | _FrontierGeometry
)


class _RoomAddition(TypedDict):
    id: str
    change_type: str
    geometry: _PolygonGeometry


class _NewRooms(TypedDict, total=False):
    regions: list[str]


class _RoomChanges(TypedDict, total=False):
    regions: list[_RoomAddition]


class _SpatialChanges(TypedDict):
    adds: _NewRooms
    changes: _RoomChanges


class LayerFields(TypedDict):
    layer_type: str
    changelog: NotRequired[_SpatialChanges]
    geometry: NotRequired[_LayerGeometry]
    detections: NotRequired[list[_Detection]]
    list: NotRequired[list[HazardFields]]


class _AggregateFloor(TypedDict):
    geometry: FloorGeometry


class _Map(TypedDict):
    layers: NotRequired[list[LayerFields]]
    aggregate_floor_type: NotRequired[_AggregateFloor]
    map_header: _Header
    points2d: list[_Point]
    poses2d: list[_Pose]
    typed_poses: NotRequired[_TypedPoses]
    regions: list[_Polygon]
    borders: NotRequired[list[_Polygon]]
    objects: NotRequired[list[_Object]]
    zones: NotRequired[list[_Zone]]
    keepoutzones: NotRequired[list[_Polygon]]
    observed_zones: NotRequired[list[_Zone]]
    doors: NotRequired[list[_Door]]


class MapDocument(TypedDict):
    format_version: str
    maps: list[_Map]


def _number(value: float) -> float:
    if type(value) not in (float, int) or not isfinite(value):
        raise ValueError("Expected a finite map measurement")
    return value


def _identifier(value: str) -> str:
    if not value:
        raise ValueError("Invalid map object ID")
    return value


def _position(pair: list[float]) -> MapPoint:
    if len(pair) != 2:
        raise ValueError("Expected a map coordinate pair")
    return MapPoint(_number(pair[0]), _number(pair[1]))


def _read_points(rows: list[_Point]) -> dict[str, MapPoint]:
    points: dict[str, MapPoint] = {}
    for row in rows:
        key = _identifier(row["id"])
        if key in points:
            raise ValueError("Duplicate map point ID")
        points[key] = _position(row["coordinates"])
    return points


def _read_poses(rows: list[_Pose]) -> dict[str, MapPose]:
    poses: dict[str, MapPose] = {}
    for row in rows:
        key = _identifier(row["id"])
        if key in poses:
            raise ValueError("Duplicate map pose ID")
        poses[key] = MapPose(
            _position(row["coordinates"]), _number(row["ori_rad"])
        )
    return poses


def _pose_group(
    group: _PoseGroup | None, poses: Mapping[str, MapPose]
) -> tuple[MapPose, ...] | None:
    if group is None:
        return None
    geometry = group["geometry"]
    if geometry["type"] == "pose":
        ids = [geometry["id"]]
    elif geometry["type"] == "multipose":
        ids = geometry["ids"]
    else:
        raise ValueError("Expected pose geometry")
    try:
        return tuple(poses[_identifier(key)] for key in ids)
    except KeyError:
        raise ValueError("Geometry references an unknown map pose") from None


def _vertices(
    ids: list[str], points: Mapping[str, MapPoint]
) -> tuple[MapPoint, ...]:
    try:
        return tuple(points[_identifier(key)] for key in ids)
    except KeyError:
        raise ValueError("Geometry references an unknown map point") from None


def _ring[T](vertices: list[T]) -> list[T]:
    if len(vertices) < 4 or vertices[0] != vertices[-1]:
        raise ValueError(
            "Expected a closed polygon with at least three vertices"
        )
    return vertices[:-1]


def _positions(pairs: list[list[float]]) -> list[MapPoint]:
    return [_position(pair) for pair in pairs]


def _inline_polygon(rings: _Rings) -> MapPolygon:
    if not rings:
        raise ValueError("Missing polygon outline")
    outlines = tuple(tuple(_ring(_positions(ring))) for ring in rings)
    return MapPolygon(outlines, name=None)


def _multipolygon(rows: _MultiPolygon) -> tuple[MapPolygon, ...]:
    """Read inline coordinate rings, which do not use the map point table."""
    return tuple(_inline_polygon(rings) for rings in rows)


def _floor_types(geometry: _LayerGeometry) -> tuple[FloorSurface, ...]:
    if geometry["type"] != "floor_type_multipolygon2d":
        raise ValueError("Expected floor type polygon geometry")
    surfaces = geometry["list"]
    result: list[FloorSurface] = []
    for surface in surfaces:
        kind = surface["floor_type"]
        result.append(
            FloorSurface(
                FloorType(kind) if kind in FloorType else kind,
                _multipolygon(surface["coordinates"]),
            )
        )
    return tuple(result)


def _layer(
    layers: Mapping[str, LayerFields], kind: str
) -> _LayerGeometry | None:
    if kind not in layers:
        return None
    layer = layers[kind]
    if "geometry" not in layer:
        raise TypeError("Expected map layer geometry")
    return layer["geometry"]


def _added_spaces(
    layers: Mapping[str, LayerFields], rooms: Mapping[str, MapPolygon]
) -> tuple[AddedSpace, ...] | None:
    if "deltas" not in layers:
        return None
    layer = layers["deltas"]
    if "changelog" not in layer:
        raise ValueError("Missing map change log")
    log = layer["changelog"]
    result = [
        AddedSpace(key, True, (rooms[key],))
        for key in log["adds"].get("regions", ())
    ]
    result.extend(
        AddedSpace(change["id"], False, _polygon_geometry(change["geometry"]))
        for change in log["changes"].get("regions", ())
        if change["change_type"] == "adds"
    )
    return tuple(result)


def _detection_polygon(geometry: _InlinePolygon) -> MapPolygon:
    if geometry["type"] != "polygon2d":
        raise ValueError("Expected a detection polygon")
    return _inline_polygon(geometry["coordinates"])


def _visual_debris(
    layers: Mapping[str, LayerFields],
) -> tuple[VisualDebris, ...] | None:
    if "visual_debris" not in layers:
        return None
    layer = layers["visual_debris"]
    if "detections" not in layer or not layer["detections"]:
        raise ValueError("Expected visual debris detections")
    detections: list[VisualDebris] = []
    for row in layer["detections"]:
        if not row["classifications"]:
            raise ValueError("Expected debris classifications")
        classifications: list[DebrisClassification] = []
        for entry in row["classifications"]:
            score = entry["score"]
            if not 0 <= score <= 100:
                raise ValueError("Invalid debris classification score")
            classifications.append(
                DebrisClassification(DebrisType(entry["type"]), score)
            )
        detections.append(
            VisualDebris(
                _identifier(row["id"]),
                _detection_polygon(row["geometry"]),
                tuple(classifications),
            )
        )
    return tuple(detections)


def _hazards(
    layers: Mapping[str, LayerFields],
) -> tuple[MapHazard, ...] | None:
    if "hazards" not in layers:
        return None
    layer = layers["hazards"]
    if "list" not in layer:
        raise TypeError("Expected a hazard array")
    return tuple(
        MapHazard(
            _identifier(row["id"]),
            _identifier(row["ml_event_id"]),
            _detection_polygon(row["geometry"]),
        )
        for row in layer["list"]
    )


def _compact_pose(values: list[float]) -> MapPose:
    if len(values) != 3:
        raise ValueError("Expected a map position and orientation")
    x, y, angle = values
    return MapPose(MapPoint(_number(x), _number(y)), _number(angle))


def _escape_events(
    layers: Mapping[str, LayerFields],
) -> tuple[MapEscapeEvent, ...] | None:
    geometry = _layer(layers, "escape_events")
    if geometry is None:
        return None
    if geometry["type"] != "pose2dconcise_event":
        raise ValueError("Expected mapped escape events")
    events: list[MapEscapeEvent] = []
    for row in geometry["list"]:
        kind = row["event"]
        events.append(
            MapEscapeEvent(
                EscapeEventType(kind) if kind in EscapeEventType else kind,
                _compact_pose(row["pose"]),
            )
        )
    return tuple(events)


def _ride_up_poses(
    layers: Mapping[str, LayerFields],
) -> tuple[MapPose, ...] | None:
    geometry = _layer(layers, "tmp_rideup")
    if geometry is None:
        return None
    if geometry["type"] != "pose2d_concise":
        raise ValueError("Expected ride-up poses")
    return tuple(_compact_pose(values) for values in geometry["list"])


def _coverage(
    layers: Mapping[str, LayerFields],
) -> tuple[MapCoverage, ...] | None:
    modes = _layer(layers, "operatingMode_coverage_poly")
    if modes is None:
        polygons = _polygon_layer(layers, "coverage_poly")
        return None if polygons is None else (MapCoverage(None, polygons),)
    if modes["type"] != "operatingMode_multipolygon2d":
        raise ValueError("Expected coverage polygons by operating mode")
    result: list[MapCoverage] = []
    for entry in modes["list"]:
        code = entry["operatingMode"]
        if type(code) is not int or code < 0:
            raise ValueError("Expected a nonnegative coverage mode bitmask")
        result.append(
            MapCoverage(
                CoverageMode(code), _multipolygon(entry["coordinates"])
            )
        )
    return tuple(result)


def _polygon_layer(
    layers: Mapping[str, LayerFields], kind: str
) -> tuple[MapPolygon, ...] | None:
    geometry = _layer(layers, kind)
    if geometry is None:
        return None
    return _polygon_geometry(geometry)


def _polygon_geometry(geometry: _LayerGeometry) -> tuple[MapPolygon, ...]:
    if geometry["type"] != "multipolygon2d":
        raise ValueError("Expected multipolygon geometry")
    return _multipolygon(geometry["coordinates"])


def _point_layer(
    layers: Mapping[str, LayerFields], kind: str
) -> MapPointLayer | None:
    geometry = _layer(layers, kind)
    if geometry is None:
        return None
    if geometry["type"] != "multipoint2d":
        raise ValueError(f"Expected point geometry for {kind}")
    size = _position(geometry["point_area"])
    return MapPointLayer(
        tuple(_positions(geometry["coordinates"])), size.x, size.y
    )


def _frontiers(
    layers: Mapping[str, LayerFields], points: Mapping[str, MapPoint]
) -> tuple[tuple[MapPoint, ...], ...] | None:
    geometry = _layer(layers, "frontiers")
    if geometry is None:
        return None
    if geometry["type"] != "multilinestring":
        raise ValueError("Expected frontier line geometry")
    return tuple(_line(ids, points) for ids in geometry["ids"])


def _line(
    ids: list[str], points: Mapping[str, MapPoint]
) -> tuple[MapPoint, ...]:
    vertices = _vertices(ids, points)
    if len(vertices) < 2:
        raise ValueError("Expected at least two points for a line")
    return vertices


def _polygon_rows[T: _Polygon](
    rows: list[T], points: Mapping[str, MapPoint]
) -> Iterator[tuple[str, T, MapPolygon]]:
    seen: set[str] = set()
    for row in rows:
        key = _identifier(row["id"])
        if key in seen:
            raise ValueError("Duplicate polygon ID within a map collection")
        seen.add(key)
        geometry = row["geometry"]
        if geometry["type"] != "polygon":
            raise ValueError("Expected polygon geometry")
        rings = geometry["ids"]
        if not rings:
            raise ValueError("Missing polygon outline")
        outlines = tuple(_vertices(_ring(ring), points) for ring in rings)
        name = None
        if "name" in row:
            name = row["name"]
        yield key, row, MapPolygon(outlines, name)


def _polygons(
    rows: list[_Polygon], points: Mapping[str, MapPoint]
) -> Mapping[str, MapPolygon]:
    return MappingProxyType(
        {key: shape for key, _, shape in _polygon_rows(rows, points)}
    )


def _objects(
    rows: list[_Object],
    points: Mapping[str, MapPoint],
    rooms: Mapping[str, MapPolygon],
) -> Mapping[str, MapObject]:
    result: dict[str, MapObject] = {}
    for key, row, shape in _polygon_rows(rows, points):
        room_id = _identifier(row["region_id"])
        # Classic removes inferred objects whose room is no longer in the map.
        if room_id not in rooms:
            continue
        kind = row["object_type"]
        if kind in MapObjectType:
            kind = MapObjectType(kind)
        result[key] = MapObject(
            shape.outlines, shape.name, kind, room_id, rooms[room_id]
        )
    return MappingProxyType(result)


def _zones(
    rows: list[_Zone],
    points: Mapping[str, MapPoint],
    objects: Mapping[str, MapObject] | None,
) -> Mapping[str, MapZone]:
    result: dict[str, MapZone] = {}
    for key, row, shape in _polygon_rows(rows, points):
        ids = read_ids(row.get("related_objects"))
        links = None
        if ids is not None:
            links = MappingProxyType(
                {
                    object_id: objects.get(object_id)
                    if objects is not None
                    else None
                    for object_id in ids
                }
            )
        result[key] = MapZone(
            shape.outlines, shape.name, read_zone_extent(row), links
        )
    return MappingProxyType(result)


def _doors(
    rows: list[_Door],
    points: Mapping[str, MapPoint],
    rooms: Mapping[str, MapPolygon],
) -> Mapping[str, MapDoor]:
    doors: dict[str, MapDoor] = {}
    for row in rows:
        key = _identifier(row["id"])
        if key in doors:
            raise ValueError("Duplicate door ID")
        geometry = row["geometry"]
        if geometry["type"] != "linestring":
            raise ValueError("Expected door line geometry")
        vertices = _line(geometry["ids"], points)
        pair = _identifier(row["region1"]), _identifier(row["region2"])
        if any(room not in rooms for room in pair):
            raise ValueError("Door references an unknown room")
        doors[key] = MapDoor(pair, vertices)
    return MappingProxyType(doors)


def parse_map_geometry(
    document: MapDocument, *, robot_id: str, version: MapVersion | str
) -> MapGeometry:
    """Select a persistent revision or a static map by ID from Classic UMF."""
    if isinstance(version, MapVersion):
        map_id, version_id = version.map_id, version.version_id
    else:
        map_id, version_id = version, None
    if not robot_id or not map_id:
        raise ValueError("Expected robot and map identifiers")
    format_version = document["format_version"]
    if not format_version:
        raise ValueError("Missing spatial map format version")
    selected = None
    for item in document["maps"]:
        header = item["map_header"]
        if header["id"] != map_id:
            continue
        if version_id is not None and header["version"] != version_id:
            continue
        if selected is not None:
            raise ValueError("Duplicate requested map revision")
        selected = item
    if selected is None:
        raise ValueError("Missing requested map revision")
    header = selected["map_header"]
    if not header["version"]:
        raise ValueError("Missing map version")
    points = _read_points(selected["points2d"])
    rooms = _polygons(selected["regions"], points)
    objects = (
        _objects(selected["objects"], points, rooms)
        if "objects" in selected
        else None
    )
    poses = _read_poses(selected["poses2d"])
    groups: _TypedPoses = selected.get("typed_poses", {})
    rows = selected.get("layers", [])
    layers: dict[str, LayerFields] = {}
    for layer in rows:
        layers.setdefault(layer["layer_type"], layer)
    floor = _layer(layers, "floor_type")
    return MapGeometry(
        coverage=_coverage(layers),
        coverage_points=_point_layer(layers, "coverage"),
        dirt_points=_point_layer(layers, "dirt"),
        multipass_dirt_points=_point_layer(layers, "multipass_dirt"),
        clutter=_polygon_layer(layers, "clutter"),
        hazards=_hazards(layers),
        visual_debris=_visual_debris(layers),
        added_spaces=_added_spaces(layers, rooms),
        escape_events=_escape_events(layers),
        ride_up_poses=_ride_up_poses(layers),
        frontiers=_frontiers(layers, points),
        floor_types=_floor_types(floor) if floor is not None else None,
        aggregate_floor_types=_floor_types(
            selected["aggregate_floor_type"]["geometry"]
        )
        if "aggregate_floor_type" in selected
        else None,
        mission_id=header.get("mission_id"),
        mission_number=header.get("nmssn"),
        created_at=datetime.fromtimestamp(int(header["create_time"]), UTC)
        if "create_time" in header
        else None,
        robot_id=robot_id,
        version=MapVersion(map_id, header["version"]),
        format_version=format_version,
        resolution=_number(header["resolution"]),
        robot_orientation_rad=_number(header["robot_orientation_rad"])
        if "robot_orientation_rad" in header
        else None,
        user_orientation_rad=_number(header["user_orientation_rad"])
        if "user_orientation_rad" in header
        else None,
        rooms=rooms,
        dock_poses=_pose_group(groups.get("dock_poses"), poses),
        start_poses=_pose_group(groups.get("start_pose"), poses),
        end_poses=_pose_group(groups.get("end_pose"), poses),
        borders=_polygons(selected["borders"], points)
        if "borders" in selected
        else None,
        objects=objects,
        zones=_zones(selected["zones"], points, objects)
        if "zones" in selected
        else None,
        keep_out_zones=_polygons(selected["keepoutzones"], points)
        if "keepoutzones" in selected
        else None,
        observed_zones=_zones(selected["observed_zones"], points, objects)
        if "observed_zones" in selected
        else None,
        doors=_doors(selected["doors"], points, rooms)
        if "doors" in selected
        else None,
    )
