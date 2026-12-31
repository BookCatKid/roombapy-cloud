"""Classic mission maps selected from history and robot capabilities."""

from base64 import b64decode
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import NotRequired, TypedDict

from .commands import AreaType
from .geometry import (
    MapFloor,
    MapGeometry,
    MapPolygon,
    MapRunLayers,
)
from .maps import MapVersion
from .missions import Mission, RoomVisit, VisitStatus, ZoneVisit


class MissionMapKind(StrEnum):
    """Rendered mission layer requested from AssetMissionMapCommand."""

    CLEAN = "clean"
    WIFI = "wifi"


class MissionMapRoute(StrEnum):
    """Route selected for a mission map from Classic capabilities and history."""

    NONE = "none"
    PERSISTENT = "persistent"
    STATIC_UMF = "static_umf"
    STATIC_RENDERED = "static_rendered"


@dataclass(frozen=True, slots=True)
class RenderedMissionMap:
    """Decoded image from the rendered static mission map endpoint.

    image is the Base64 JSON field decoded to image file bytes. Classic decodes
    those bytes with Android BitmapFactory or native stb_image, rather than
    parsing raw pixels. max_width and max_height are the response maxWidth and
    maxHeight fields, not inferred pixel dimensions of the decoded image.
    """

    map_id: str = field(repr=False)
    kind: MissionMapKind
    max_width: int
    max_height: int
    image: bytes = field(repr=False)
    rendered_layers: tuple[str, ...] = field(repr=False)
    wifi_bad_regions: int | None = None
    wifi_legend_metadata: Mapping[str, object] | None = field(
        default=None, repr=False
    )


class MissionMapAssociation(StrEnum):
    """Whether a UMF snapshot's header identifies a specific mission run."""

    MATCHED = "matched"
    MISMATCHED = "mismatched"
    UNIDENTIFIED = "unidentified"


@dataclass(frozen=True, slots=True)
class MissedArea:
    """Unfinished room or zone visits joined to saved floor geometry.

    An area is missed when this mission has an error, skipped or upcoming
    visit on the revision and no completed visit for that area on it.
    Unknown status codes are not classified as missed.
    """

    kind: AreaType
    area_id: str = field(repr=False)
    name: str | None = field(repr=False)
    polygon: MapPolygon | None = field(repr=False)
    visits: tuple[RoomVisit | ZoneVisit, ...] = field(repr=False)

    @property
    def version(self) -> MapVersion:
        return self.visits[0].version


@dataclass(frozen=True, slots=True)
class MissionRunMap:
    """One mission joined to one fetched map revision snapshot.

    floor always contains saved structural geometry for the supplied
    revision. run contains mission-day layers only when the map header
    identifies this mission and the mission references the revision.
    Otherwise run is None while raw layers remain on geometry.run_layers.
    missed_areas is None when the mission timeline is unavailable.
    """

    association: MissionMapAssociation
    floor: MapFloor = field(repr=False)
    run: MapRunLayers | None = field(repr=False)
    missed_areas: tuple[MissedArea, ...] | None = field(repr=False)


def _mission_references_version(mission: Mission, version: MapVersion) -> bool:
    if mission.maps is not None and version in mission.maps:
        return True
    if any(visit.version == version for visit in mission.visits or ()):
        return True
    if any(
        target.target.version == version
        for target in mission.target_visits or ()
    ):
        return True
    if any(
        traversal.version == version
        for traversal in mission.room_traversals or ()
    ):
        return True
    if mission.static_map_id == version.map_id:
        return True
    return bool(
        mission.static_v4_map_ids
        and version.map_id in mission.static_v4_map_ids
    )


def _missed_areas(
    mission: Mission, floor: MapFloor
) -> tuple[MissedArea, ...] | None:
    if mission.visits is None:
        return None
    grouped: dict[tuple[AreaType, str], list[RoomVisit | ZoneVisit]] = {}
    for visit in mission.visits:
        if visit.version != floor.version:
            continue
        kind = AreaType.ROOM if isinstance(visit, RoomVisit) else AreaType.ZONE
        grouped.setdefault((kind, visit.area_id), []).append(visit)
    missed: list[MissedArea] = []
    for (kind, area_id), visits in grouped.items():
        if any(visit.status is VisitStatus.COMPLETE for visit in visits):
            continue
        unfinished = tuple(
            visit
            for visit in visits
            if visit.status
            in (VisitStatus.ERROR, VisitStatus.SKIPPED, VisitStatus.UPCOMING)
        )
        if not unfinished:
            continue
        if kind is AreaType.ROOM:
            polygon = floor.rooms.get(area_id)
        elif floor.zones is None:
            polygon = None
        else:
            polygon = floor.zones.get(area_id)
        names = {visit.name for visit in unfinished if visit.name is not None}
        name: str | None
        if len(names) == 1:
            name = names.pop()
        elif not names and polygon is not None:
            name = polygon.name
        else:
            name = None
        missed.append(MissedArea(kind, area_id, name, polygon, unfinished))
    return tuple(missed)


def _association(
    mission: Mission, geometry: MapGeometry
) -> MissionMapAssociation:
    header_id = geometry.mission_id
    header_number = geometry.mission_number
    if header_id is None and header_number is None:
        return MissionMapAssociation.UNIDENTIFIED
    if (
        header_id is not None
        and mission.mission_id is not None
        and header_id != mission.mission_id
    ):
        return MissionMapAssociation.MISMATCHED
    if header_number is not None and header_number != mission.number:
        return MissionMapAssociation.MISMATCHED
    if (header_id is not None and mission.mission_id == header_id) or (
        header_number is not None and mission.number == header_number
    ):
        return MissionMapAssociation.MATCHED
    return MissionMapAssociation.UNIDENTIFIED


def join_mission_run(mission: Mission, geometry: MapGeometry) -> MissionRunMap:
    """Join supplied mission history to one supplied map revision.

    This does not perform I/O. Saved floor geometry is always returned.
    Mission-day layers are exposed only when the map header identifies this
    run and the mission references the revision. Unfinished visits on the
    revision become missed_areas, or None when the timeline is unavailable.
    """
    if not mission.robot_id or mission.robot_id != geometry.robot_id:
        raise ValueError("Map must belong to the mission's robot")
    floor = geometry.floor
    if not _mission_references_version(mission, geometry.version):
        return MissionRunMap(
            MissionMapAssociation.MISMATCHED,
            floor,
            None,
            None,
        )
    association = _association(mission, geometry)
    run = (
        geometry.run_layers
        if association is MissionMapAssociation.MATCHED
        else None
    )
    return MissionRunMap(
        association,
        floor,
        run,
        _missed_areas(mission, floor),
    )


@dataclass(frozen=True, slots=True)
class MissionMapRevision:
    """One reported persistent revision and its fetched geometry.

    geometry is None when the service answers HTTP 400 (the app's unavailable
    or missing UMF result). status_code records that response without hiding
    which revision was requested. run joins geometry to the requested mission.
    """

    version: MapVersion = field(repr=False)
    geometry: MapGeometry | None = field(repr=False)
    status_code: int | None = None
    run: MissionRunMap | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class MissionMap:
    """A mission map fetched through the route selected for this robot.

    static_map_id is a stored rendered map identifier; requested_static_map_id
    is the request-only identifier from history and never triggers a read.
    static_v4_map_ids preserves every reported static V4 identifier. revisions
    preserves every persistent entry in report order, including repeats.
    map_id identifies the single map requested by the static routes.
    """

    route: MissionMapRoute
    static_map_id: str | None = field(repr=False)
    requested_static_map_id: str | None = field(repr=False)
    static_v4_map_ids: tuple[str, ...] | None = field(repr=False)
    revisions: tuple[MissionMapRevision, ...] | None = field(repr=False)
    geometry: MapGeometry | None = field(repr=False)
    rendered: RenderedMissionMap | None = field(repr=False)
    map_id: str | None = field(default=None, repr=False)
    status_code: int | None = None
    run: MissionRunMap | None = field(default=None, repr=False)

    @property
    def runs(self) -> tuple[MissionRunMap, ...]:
        """Return joined runs in report order, including repeated revisions."""
        if self.revisions is not None:
            return tuple(
                revision.run
                for revision in self.revisions
                if revision.run is not None
            )
        if self.run is not None:
            return (self.run,)
        return ()


class RenderedMapResponse(TypedDict):
    map_id: str
    image: str
    maxWidth: int
    maxHeight: int
    renderedLayers: NotRequired[list[object]]
    wifiBadRegions: NotRequired[int]
    wifiLegendMetadata: NotRequired[dict[str, object]]


def parse_rendered_mission_map(
    response: RenderedMapResponse, *, map_id: str, kind: MissionMapKind
) -> RenderedMissionMap:
    """Read AssetMissionMapCommand's rendered JSON response as the app does."""
    if response["map_id"] != map_id:
        raise ValueError("Map response identifier mismatch")
    max_width = response["maxWidth"]
    max_height = response["maxHeight"]
    if max_width < 0 or max_height < 0:
        raise ValueError("Invalid map dimensions")
    image = b64decode(response["image"], validate=True)
    if not image:
        raise ValueError("Missing map image")
    raw_layers = response.get("renderedLayers")
    layers = (
        tuple(item for item in raw_layers if isinstance(item, str))
        if isinstance(raw_layers, list)
        else ()
    )
    actual_kind = (
        MissionMapKind.WIFI if "wifi" in layers else MissionMapKind.CLEAN
    )
    if actual_kind is not kind:
        raise ValueError("Map type mismatch")
    bad_regions = response.get("wifiBadRegions")
    legend = response.get("wifiLegendMetadata")
    return RenderedMissionMap(
        map_id=map_id,
        kind=kind,
        max_width=max_width,
        max_height=max_height,
        image=image,
        rendered_layers=layers,
        wifi_bad_regions=bad_regions if type(bad_regions) is int else None,
        wifi_legend_metadata=(
            MappingProxyType(dict(legend))
            if isinstance(legend, dict)
            else None
        ),
    )
