"""Compare the recorded geometry of two revisions of the same floor."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import pairwise
from typing import override

from .geometry import MapFloor, MapPoint, MapPolygon

type _Coordinate = tuple[float, float]
type _Edge = tuple[_Coordinate, _Coordinate]
type _Ring = tuple[_Edge, ...]


def _ring_edges(ring: tuple[MapPoint, ...]) -> _Ring:
    points = tuple((p.x, p.y) for p in ring)
    return tuple(
        sorted(
            (min(a, b), max(a, b)) for a, b in pairwise((*points, points[0]))
        )
    )


def _outline(polygon: MapPolygon) -> tuple[_Ring, tuple[_Ring, ...]]:
    outer, *holes = polygon.outlines
    return _ring_edges(outer), tuple(
        sorted(_ring_edges(hole) for hole in holes)
    )


@dataclass(frozen=True, slots=True)
class MapAreaChanges:
    """Changes by reported ID within a single layer.

    Names and edge sequences are compared independently; an area can
    appear in both changed collections. A new or removed ID establishes
    no successor relationship. Ring start, direction and hole order do
    not affect the comparison.
    """

    added: tuple[str, ...]
    removed: tuple[str, ...]
    names_changed: tuple[str, ...]
    outlines_changed: tuple[str, ...]
    unchanged: tuple[str, ...]

    @override
    def __repr__(self) -> str:
        return (
            f"MapAreaChanges(added={len(self.added)}, "
            f"removed={len(self.removed)}, "
            f"names_changed={len(self.names_changed)}, "
            f"outlines_changed={len(self.outlines_changed)}, "
            f"unchanged={len(self.unchanged)})"
        )


def _compare_areas(
    before: Mapping[str, MapPolygon], after: Mapping[str, MapPolygon]
) -> MapAreaChanges:
    names: list[str] = []
    outlines: list[str] = []
    unchanged: list[str] = []
    for key, old in before.items():
        if key not in after:
            continue
        new = after[key]
        renamed = old.name != new.name
        reshaped = _outline(old) != _outline(new)
        if renamed:
            names.append(key)
        if reshaped:
            outlines.append(key)
        if not renamed and not reshaped:
            unchanged.append(key)
    return MapAreaChanges(
        tuple(key for key in after if key not in before),
        tuple(key for key in before if key not in after),
        tuple(names),
        tuple(outlines),
        tuple(unchanged),
    )


def _compare_optional_areas(
    before: Mapping[str, MapPolygon] | None,
    after: Mapping[str, MapPolygon] | None,
) -> MapAreaChanges | None:
    if before is None or after is None:
        return None
    return _compare_areas(before, after)


@dataclass(frozen=True, slots=True)
class MapRevisionDiff:
    """Recorded changes for one robot's floor.

    Missing layers are not comparable, even when the other revision has
    an empty or nonempty layer. Coordinate comparisons are exact in the
    recorded axes; an outline change can reflect mapping or segmentation
    rather than a physical change in the home. Orientations are compared
    separately, without transforming the recorded geometry.
    """

    before: MapFloor = field(repr=False)
    after: MapFloor = field(repr=False)
    rooms: MapAreaChanges
    zones: MapAreaChanges | None
    keep_out_zones: MapAreaChanges | None
    borders: MapAreaChanges | None

    @property
    def user_orientation_changed(self) -> bool | None:
        old, new = (
            self.before.user_orientation_rad,
            self.after.user_orientation_rad,
        )
        return None if old is None or new is None else old != new

    @property
    def robot_orientation_changed(self) -> bool | None:
        old, new = (
            self.before.robot_orientation_rad,
            self.after.robot_orientation_rad,
        )
        return None if old is None or new is None else old != new

    @property
    def resolution_changed(self) -> bool:
        return self.before.resolution != self.after.resolution


def compare_map_revisions(
    before: MapFloor, after: MapFloor
) -> MapRevisionDiff:
    """Compare two saved revisions without guessing room splits or merges."""
    if (
        before.robot_id != after.robot_id
        or before.version.map_id != after.version.map_id
    ):
        raise ValueError(
            "Map revisions must belong to the same robot and floor"
        )
    return MapRevisionDiff(
        before,
        after,
        _compare_areas(before.rooms, after.rooms),
        _compare_optional_areas(before.zones, after.zones),
        _compare_optional_areas(before.keep_out_zones, after.keep_out_zones),
        _compare_optional_areas(before.borders, after.borders),
    )
