"""Standalone vector export of one Classic map revision."""

from collections.abc import Iterable
from math import inf
from xml.etree.ElementTree import Element, SubElement, tostring

from .geometry import (
    EscapeEventType,
    FloorType,
    MapFloor,
    MapGeometry,
    MapPoint,
    MapPolygon,
    MapPose,
)


def export_map_svg(
    geometry: MapFloor | MapGeometry, *, include_names: bool = False
) -> str:
    """Export a floor plan or a snapshot with its own mission overlays.

    Pass snapshot.floor for the floor alone. One drawing unit is one metre.
    The origin is the original map (0, 0). SVG reflects Y for display and
    fits the viewBox to the drawing without applying app display rotations.
    Pose headings remain in radians in the original frame.

    Names appear in SVG titles only on request. The shape of the home is
    visible even without names. Raises ValueError if there are no points.
    """
    root = Element(
        "svg",
        {
            "xmlns": "http://www.w3.org/2000/svg",
            "data-unit": "m",
            "data-origin": "0 0",
            "data-angle-unit": "rad",
        },
    )
    SubElement(root, "title").text = "Classic floor plan"
    drawing = SubElement(
        root,
        "g",
        {
            "transform": "scale(1 -1)",
            "fill-rule": "evenodd",
            "stroke-width": "0.025",
            "stroke-linejoin": "round",
        },
    )
    left = bottom = inf
    right = top = -inf

    def locate(point: MapPoint) -> None:
        nonlocal left, right, bottom, top
        left = min(left, point.x)
        right = max(right, point.x)
        bottom = min(bottom, point.y)
        top = max(top, point.y)

    def line(points: tuple[MapPoint, ...]) -> str:
        for point in points:
            locate(point)
        return "M " + " ".join(f"{p.x} {p.y}" for p in points)

    def layer(name: str, fill: str, stroke: str = "none") -> Element:
        return SubElement(drawing, "g", id=name, fill=fill, stroke=stroke)

    def polygons(parent: Element, shapes: Iterable[MapPolygon]) -> None:
        for shape in shapes:
            path = " ".join(line(ring) + " Z" for ring in shape.outlines)
            node = SubElement(parent, "path", d=path)
            if include_names and shape.name is not None:
                SubElement(node, "title").text = shape.name

    def circle(parent: Element, point: MapPoint, radius: float) -> Element:
        locate(point)
        return SubElement(
            parent, "circle", cx=str(point.x), cy=str(point.y), r=str(radius)
        )

    def marker(parent: Element, pose: MapPose) -> Element:
        node = circle(parent, pose.position, 0.055)
        node.set("data-heading", str(pose.orientation_rad))
        return node

    polygons(layer("rooms", "#f7f5ed", "#243748"), geometry.rooms.values())
    for name, surfaces, color in (
        ("aggregate-floor-types", geometry.aggregate_floor_types, "#d2e0eb"),
        ("floor-types", geometry.floor_types, "#a6d4ce"),
    ):
        if surfaces is not None:
            group = layer(name, color)
            group.set("fill-opacity", "0.65")
            for surface in surfaces:
                material = SubElement(group, "g")
                if isinstance(surface.floor_type, FloorType):
                    material.set("data-material", surface.floor_type.value)
                polygons(material, surface.polygons)

    for name, shapes, stroke in (
        ("borders", geometry.borders, "#243748"),
        ("objects", geometry.objects, "#687385"),
        ("observed-zones", geometry.observed_zones, "#ad8454"),
        ("zones", geometry.zones, "#196cc0"),
        ("keep-out-zones", geometry.keep_out_zones, "#b51d49"),
    ):
        if shapes is not None:
            polygons(layer(name, "none", stroke), shapes.values())
    if geometry.doors is not None:
        group = layer("doors", "none", "#16806b")
        for door in geometry.doors.values():
            SubElement(group, "path", d=line(door.points))

    if isinstance(geometry, MapGeometry):
        if geometry.coverage is not None:
            group = layer("coverage", "#2aa883")
            group.set("fill-opacity", "0.3")
            for report in geometry.coverage:
                area = SubElement(group, "g")
                if report.mode is not None:
                    area.set("data-mode", str(int(report.mode)))
                polygons(area, report.polygons)
        for name, samples, color in (
            ("coverage-points", geometry.coverage_points, "#237a72"),
            ("dirt", geometry.dirt_points, "#b35b00"),
            ("multipass-dirt", geometry.multipass_dirt_points, "#723700"),
        ):
            if samples is not None:
                group = layer(name, color)
                group.set("data-width", str(samples.point_width))
                group.set("data-height", str(samples.point_height))
                if name == "coverage-points":
                    group.set("opacity", "0.35")
                for point in samples.points:
                    circle(group, point, 0.025)
        if geometry.clutter is not None:
            polygons(layer("clutter", "#818c9f"), geometry.clutter)
        if geometry.hazards is not None:
            polygons(
                layer("hazards", "#ea7047"),
                (h.polygon for h in geometry.hazards),
            )
        if geometry.visual_debris is not None:
            polygons(
                layer("visual-debris", "#b35b00"),
                (d.polygon for d in geometry.visual_debris),
            )
        if geometry.added_spaces is not None:
            group = layer("added-spaces", "none", "#974ac4")
            for space in geometry.added_spaces:
                polygons(group, space.polygons)
        if geometry.frontiers is not None:
            group = layer("frontiers", "none", "#ce9500")
            for points in geometry.frontiers:
                SubElement(group, "path", d=line(points))
        for name, poses, color in (
            ("dock", geometry.dock_poses, "#243748"),
            ("start", geometry.start_poses, "#13803a"),
            ("end", geometry.end_poses, "#7745bc"),
            ("ride-up", geometry.ride_up_poses, "#c77700"),
        ):
            if poses is not None:
                group = layer(name, color)
                for pose in poses:
                    marker(group, pose)
        if geometry.escape_events is not None:
            group = layer("escape-events", "#c52638", "#fff")
            for event in geometry.escape_events:
                node = marker(group, event.pose)
                if isinstance(event.kind, EscapeEventType):
                    node.set("data-event", event.kind.value)

    if left == inf:
        raise ValueError("Cannot export a map without coordinates")
    margin = 0.1
    width = right - left + 2 * margin
    height = top - bottom + 2 * margin
    root.set("viewBox", f"{left - margin} {-top - margin} {width} {height}")
    return tostring(root, encoding="unicode")
