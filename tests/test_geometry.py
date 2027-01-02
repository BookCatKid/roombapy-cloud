"""Constructed spatial maps based on the Classic Android UMF readers."""

import base64
import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from xml.etree.ElementTree import fromstring

import httpx2

from roombapy_cloud import (
    AccountRobot,
    AppInfo,
    CloudResponseError,
    MapCreator,
    MapProcessingState,
    MapVersion,
    MissionMapAssociation,
    MissionMapKind,
    MissionMapRoute,
    RoombaCloudClient,
    RoombaCloudServiceError,
    RoomSuggestionConfidence,
    RoomType,
    VisitStatus,
    compare_map_revisions,
    export_map_svg,
    join_mission_run,
)
from roombapy_cloud.commands import AreaType
from roombapy_cloud.geometry import (
    CoverageMode,
    DebrisType,
    EscapeEventType,
    EscapeFields,
    FloorGeometry,
    FloorType,
    HazardFields,
    LayerFields,
    MapDocument,
    MapObjectType,
    MapPoint,
    MapPose,
    ModeGeometry,
    PointGeometry,
    PointLocation,
    SurfaceFields,
    parse_map_geometry,
)
from roombapy_cloud.maps import ZoneExtent
from roombapy_cloud.missions import PolygonTarget, parse_mission_history
from tests.assertions import present
from tests.fixtures import MISSION, login_response

if TYPE_CHECKING:
    from roombapy_cloud.commands import CommandPayload
    from roombapy_cloud.missions import HistoryRecord, MapVersionFields
    from roombapy_cloud.session import LoginResponse


class SpatialDocument(MapDocument):
    debug_file_header: dict[str, str]


def document() -> SpatialDocument:
    # Deliberately shuffled points and overlapping area IDs.
    return {
        "format_version": "4.2.2",
        "debug_file_header": {"robot_name": "private-device"},
        "maps": [
            {
                "map_header": {
                    "id": "floor",
                    "version": "revision",
                    "resolution": 0.1,
                    "user_orientation_rad": 0,
                    "robot_orientation_rad": 1.5,
                },
                "poses2d": [],
                "points2d": [
                    {"id": "b", "coordinates": [3, 0]},
                    {"id": "a", "coordinates": [-1.25, 0]},
                    {"id": "d", "coordinates": [4, 2]},
                    {"id": "c", "coordinates": [3, 2]},
                ],
                "regions": [
                    {
                        "id": "3",
                        "name": "Private room",
                        "geometry": {
                            "type": "polygon",
                            "ids": [["a", "b", "c", "a"]],
                        },
                    },
                    {
                        "id": "4",
                        "name": "Hall",
                        "geometry": {
                            "type": "polygon",
                            "ids": [["b", "d", "c", "b"]],
                        },
                    },
                ],
                "zones": [
                    {
                        "id": "3",
                        "name": "Table",
                        "geometry": {
                            "type": "polygon",
                            "ids": [["a", "d", "b", "a"]],
                        },
                    }
                ],
                "keepoutzones": [],
                "doors": [
                    {
                        "id": "3",
                        "region1": "3",
                        "region2": "4",
                        "geometry": {"type": "linestring", "ids": ["b", "c"]},
                    }
                ],
            }
        ],
    }


def floor_geometry(*surfaces: SurfaceFields) -> FloorGeometry:
    return {"type": "floor_type_multipolygon2d", "list": list(surfaces)}


def floor_layer(*surfaces: SurfaceFields) -> LayerFields:
    return {"layer_type": "floor_type", "geometry": floor_geometry(*surfaces)}


class SpatialMaps(unittest.TestCase):
    def parse(self, body: SpatialDocument):
        return parse_map_geometry(
            body,
            robot_id="private-unit",
            version=MapVersion("floor", "revision"),
        )

    def test_suggestions_keep_scores_and_never_replace_room_names(
        self,
    ) -> None:
        body = document()
        self.assertIsNone(self.parse(body).room_suggestions)
        body["maps"][0]["region_suggestions"] = [
            {
                "region_id": "3",
                "suggested_types": [
                    {"region_type": "dining_room", "score": 0.42},
                    {"region_type": "kitchen", "score": 0.37},
                    {"region_type": "bedroom", "score": 0},
                ],
            },
        ]
        geometry = self.parse(body)
        self.assertIs(
            geometry.floor.room_suggestions, geometry.room_suggestions
        )
        dining, kitchen, bedroom = present(geometry.room_suggestions)["3"]
        self.assertIs(dining.room_type, RoomType.DINING_ROOM)
        self.assertEqual(dining.score, 0.42)
        self.assertIs(dining.confidence, RoomSuggestionConfidence.LOW)
        self.assertIs(kitchen.room_type, RoomType.KITCHEN)
        self.assertEqual(bedroom.score, 0)
        self.assertEqual(geometry.rooms["3"].name, "Private room")

    def test_svg_preserves_map_axes_and_names_are_opt_in(self) -> None:
        body = document()
        body["maps"][0]["regions"][0]["name"] = "Bed & Bath <east>"
        snapshot = self.parse(body)
        svg = export_map_svg(snapshot.floor)
        root = fromstring(svg)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertEqual(root.get("data-unit"), "m")
        self.assertEqual(root.get("data-origin"), "0 0")
        self.assertEqual(root.get("viewBox"), "-1.35 -2.1 5.45 2.2")
        self.assertEqual(root[1].get("transform"), "scale(1 -1)")
        rooms = root.findall(".//*[@id='rooms']/{*}path")
        self.assertEqual(len(rooms), 2)
        self.assertEqual(rooms[0].get("d"), "M -1.25 0 3 0 3 2 Z")
        self.assertNotIn("Bed &amp;", svg)
        self.assertNotIn("Table", svg)
        self.assertNotIn("private-unit", svg)
        named = fromstring(export_map_svg(snapshot.floor, include_names=True))
        self.assertEqual(
            named.findtext(".//*[@id='rooms']/{*}path/{*}title"),
            "Bed & Bath <east>",
        )

    def test_svg_keeps_floor_holes_and_scopes_overlays_to_snapshot(
        self,
    ) -> None:
        body = document()
        body["maps"][0]["layers"] = [
            floor_layer(
                {
                    "floor_type": "carpet",
                    "coordinates": [
                        [
                            [[0, 0], [3, 0], [3, 2], [0, 2], [0, 0]],
                            [[1, 1], [2, 1], [2, 1.5], [1, 1]],
                        ]
                    ],
                }
            ),
            {
                "layer_type": "escape_events",
                "geometry": {
                    "type": "pose2dconcise_event",
                    "list": [{"event": "start_evade", "pose": [6, 5, -0.5]}],
                },
            },
            {"layer_type": "hazards", "list": []},
        ]
        snapshot = self.parse(body)
        floor = fromstring(export_map_svg(snapshot.floor))
        self.assertEqual(floor[1].get("fill-rule"), "evenodd")
        carpet = floor.find(".//*[@data-material='carpet']/{*}path")
        self.assertEqual(
            present(carpet).get("d"),
            "M 0 0 3 0 3 2 0 2 Z M 1 1 2 1 2 1.5 Z",
        )
        self.assertIsNone(floor.find(".//*[@id='escape-events']"))
        full = fromstring(export_map_svg(snapshot))
        self.assertEqual(full.get("viewBox"), "-1.35 -5.1 7.45 5.2")
        marker = present(full.find(".//*[@data-event='start_evade']"))
        self.assertEqual(marker.get("data-heading"), "-0.5")
        self.assertIsNotNone(full.find(".//*[@id='hazards']"))
        self.assertIsNone(full.find(".//*[@id='clutter']"))

    def test_map_revision_diff_uses_ids_and_recorded_boundaries(self):
        before = self.parse(document()).floor
        body = document()
        item = body["maps"][0]
        item["map_header"]["version"] = "next"
        item["map_header"]["user_orientation_rad"] = 1.0
        item["regions"][0]["name"] = "Renamed"
        item["regions"][0]["geometry"] = {
            "type": "polygon",
            "ids": [["b", "a", "c", "b"]],
        }
        item["regions"][1]["id"] = "5"
        present(item.get("doors"))[0]["region2"] = "5"
        present(item.get("zones"))[0]["geometry"] = {
            "type": "polygon",
            "ids": [["a", "c", "b", "a"]],
        }
        del item["keepoutzones"]
        after = parse_map_geometry(
            body,
            robot_id="private-unit",
            version=MapVersion("floor", "next"),
        ).floor
        changes = compare_map_revisions(before, after)
        self.assertEqual(changes.rooms.added, ("5",))
        self.assertEqual(changes.rooms.removed, ("4",))
        self.assertEqual(changes.rooms.names_changed, ("3",))
        self.assertEqual(changes.rooms.outlines_changed, ())
        zones = present(changes.zones)
        self.assertEqual(zones.outlines_changed, ("3",))
        self.assertEqual(zones.names_changed, ())
        self.assertIsNone(changes.keep_out_zones)
        self.assertTrue(changes.user_orientation_changed)
        self.assertFalse(changes.robot_orientation_changed)
        self.assertFalse(changes.resolution_changed)
        self.assertIn("Private room", repr(changes))

    def test_map_revision_diff_distinguishes_empty_and_unknown_layers(self):
        before = self.parse(document()).floor
        unchanged = compare_map_revisions(before, before)
        self.assertEqual(unchanged.rooms.unchanged, ("3", "4"))
        self.assertEqual(present(unchanged.zones).unchanged, ("3",))
        self.assertEqual(present(unchanged.keep_out_zones).added, ())
        self.assertIsNone(unchanged.borders)
        after = replace(before, user_orientation_rad=None, zones=None)
        changed = compare_map_revisions(before, after)
        self.assertIsNone(changed.zones)
        self.assertIsNone(changed.user_orientation_changed)

    def test_room_lookup_preserves_overlaps_and_excludes_shared_doorways(self):
        body = document()
        item = body["maps"][0]
        item["regions"].append(
            {**item["regions"][0], "id": "overlap", "name": "Other"}
        )
        item["layers"] = [
            {
                "layer_type": "escape_events",
                "geometry": {
                    "type": "pose2dconcise_event",
                    "list": [{"event": "start_stuck", "pose": [2, 1, 0]}],
                },
            }
        ]
        floor = self.parse(body)
        (event,) = present(floor.escape_events)
        rooms = floor.rooms_at(event.pose.position)
        self.assertEqual(list(rooms), ["3", "overlap"])
        self.assertEqual(rooms["3"].area, 4.25)
        self.assertEqual(floor.rooms_at(MapPoint(3, 1)), {})
        self.assertEqual(
            floor.rooms_at(present(floor.doors)["3"].points[0]), {}
        )
        self.assertEqual(list(floor.rooms_at(MapPoint(3.25, 1))), ["4"])
        self.assertEqual(floor.rooms_at(MapPoint(0, 8)), {})

    def test_concave_surface_excludes_holes_and_boundaries_in_either_winding(
        self,
    ):
        body = document()
        outer: list[list[float]] = [
            [0, 0],
            [5, 0],
            [5, 2],
            [3, 2],
            [3, 5],
            [0, 5],
            [0, 0],
        ]
        hole: list[list[float]] = [[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]
        for shell in (outer, outer[::-1]):
            body["maps"][0]["layers"] = [
                floor_layer(
                    {
                        "floor_type": "carpet",
                        "coordinates": [[shell, hole]],
                    }
                )
            ]
            polygon = present(self.parse(body).floor_types)[0].polygons[0]
            self.assertEqual(polygon.area, 18)
            for point in (
                (0, 0),
                (3, 2),
                (0, 3),
                (1, 1.5),
                (1.5, 1.5),
                (4, 4),
            ):
                self.assertFalse(polygon.contains(MapPoint(*point)))
            for point in ((0.5, 1), (2.5, 2), (4, 1), (1.5, 3.25)):
                self.assertTrue(polygon.contains(MapPoint(*point)))

    def test_saved_zone_and_room_can_overlap_without_sharing_identity(
        self,
    ) -> None:
        geometry = self.parse(document())
        point = MapPoint(2, 0.5)
        for floor in (geometry, geometry.floor):
            self.assertEqual(floor.rooms_at(point)["3"].name, "Private room")
            self.assertEqual(present(floor.zones_at(point))["3"].name, "Table")
            self.assertEqual(floor.zones_at(MapPoint(3, 0)), {})
            self.assertIsNone(replace(floor, zones=None).zones_at(point))

    def test_diagonal_edges_exclude_only_points_on_the_segment(self):
        triangle = self.parse(document()).rooms["4"]
        self.assertIs(
            triangle.locate(MapPoint(3.5, 1)), PointLocation.BOUNDARY
        )
        self.assertIs(
            triangle.locate(MapPoint(3.5, 1.0001)), PointLocation.INTERIOR
        )
        self.assertIs(
            triangle.locate(MapPoint(3.5, 0.9999)), PointLocation.EXTERIOR
        )
        self.assertFalse(triangle.contains(MapPoint(3.5, 1)))
        self.assertTrue(triangle.contains(MapPoint(3.5, 1.0001)))
        self.assertFalse(triangle.contains(MapPoint(3.5, 0.9999)))

    def test_empty_event_layers_are_distinct_from_missing_layers(self):
        body = document()
        missing = self.parse(body)
        self.assertIsNone(missing.added_spaces)
        self.assertIsNone(missing.visual_debris)
        self.assertIn("hazards=None", repr(missing))
        self.assertIsNone(missing.hazards)
        self.assertIsNone(missing.escape_events)
        self.assertIsNone(missing.ride_up_poses)
        body["maps"][0]["layers"] = [
            {"layer_type": "hazards", "list": []},
            {
                "layer_type": "escape_events",
                "geometry": {"type": "pose2dconcise_event", "list": []},
            },
            {
                "layer_type": "tmp_rideup",
                "geometry": {"type": "pose2d_concise", "list": []},
            },
        ]
        empty = self.parse(body)
        self.assertIn("hazards=()", repr(empty.run_layers))
        self.assertEqual(empty.hazards, ())
        self.assertEqual(empty.escape_events, ())
        self.assertEqual(empty.ride_up_poses, ())

    def test_malformed_compact_poses_are_not_positions(self):
        poses: list[list[float]] = [
            [1, 2],
            [0, 0, 0, 0],
            [1, True, 0],
            [1, 2, float("inf")],
        ]
        for pose in poses:
            body = document()
            body["maps"][0]["layers"] = [
                {
                    "layer_type": "tmp_rideup",
                    "geometry": {"type": "pose2d_concise", "list": [pose]},
                }
            ]
            self.assertRaises(ValueError, self.parse, body)

    def test_mode_coverage_precedes_unclassified_coverage_in_either_order(
        self,
    ):
        ring: list[list[float]] = [[0, 0], [3, 0], [0, 2], [0, 0]]
        simple: LayerFields = {
            "layer_type": "coverage_poly",
            "geometry": {"type": "multipolygon2d", "coordinates": [[ring]]},
        }
        geometry: ModeGeometry = {
            "type": "operatingMode_multipolygon2d",
            "list": [
                {"operatingMode": 6, "coordinates": [[ring]]},
                {"operatingMode": 24, "coordinates": []},
                {"operatingMode": 0, "coordinates": []},
                {"operatingMode": 65, "coordinates": []},
            ],
        }
        modes: LayerFields = {
            "layer_type": "operatingMode_coverage_poly",
            "geometry": geometry,
        }
        body = document()
        item = body["maps"][0]
        item["layers"] = [simple]
        (plain,) = present(self.parse(body).coverage)
        self.assertIsNone(plain.mode)
        self.assertEqual(plain.polygons[0].outlines[0][1], MapPoint(3, 0))
        for layers in ([simple, modes], [modes, simple]):
            item["layers"] = layers
            combined, other, zero, future = present(self.parse(body).coverage)
            self.assertEqual(
                combined.mode, CoverageMode.VACUUMING | CoverageMode.MOPPING
            )
            self.assertEqual(combined.polygons, plain.polygons)
            self.assertEqual(
                other.mode, CoverageMode.TRAINING | CoverageMode.MONITORING
            )
            self.assertIs(zero.mode, CoverageMode(0))
            self.assertEqual(int(present(future.mode)), 65)
        geometry["list"].clear()
        self.assertEqual(self.parse(body).coverage, ())

    def test_invalid_mode_does_not_silently_use_generic_coverage(self):
        body = document()
        body["maps"][0]["layers"] = [
            {
                "layer_type": "coverage_poly",
                "geometry": {"type": "multipolygon2d", "coordinates": []},
            },
            {
                "layer_type": "operatingMode_coverage_poly",
                "geometry": {
                    "type": "operatingMode_multipolygon2d",
                    "list": [{"operatingMode": True, "coordinates": []}],
                },
            },
        ]
        self.assertRaises(ValueError, self.parse, body)

    def test_point_samples_and_frontiers_use_different_coordinate_sources(
        self,
    ):
        body = document()
        sample: PointGeometry = {
            "type": "multipoint2d",
            "point_area": [0.25, 0.5],
            "coordinates": [[7.25, 9], [7.25, 9]],
        }
        body["maps"][0]["layers"] = [
            {"layer_type": "coverage", "geometry": sample},
            {"layer_type": "dirt", "geometry": {**sample, "coordinates": []}},
            {
                "layer_type": "frontiers",
                "geometry": {
                    "type": "multilinestring",
                    "ids": [["a", "b", "d"], ["c", "d"]],
                },
            },
            {
                "layer_type": "clutter",
                "geometry": {"type": "multipolygon2d", "coordinates": []},
            },
        ]
        result = self.parse(body)
        self.assertIsNone(result.coverage)
        self.assertEqual(result.clutter, ())
        coverage = present(result.coverage_points)
        frontiers = present(result.frontiers)
        self.assertEqual(coverage.points, (MapPoint(7.25, 9),) * 2)
        self.assertEqual(coverage.point_width, 0.25)
        self.assertEqual(coverage.point_height, 0.5)
        self.assertEqual(present(result.dirt_points).points, ())
        self.assertIsNone(self.parse(document()).dirt_points)
        self.assertEqual(
            frontiers[0],
            (MapPoint(-1.25, 0), MapPoint(3, 0), MapPoint(4, 2)),
        )
        self.assertEqual(frontiers[1], (MapPoint(3, 2), MapPoint(4, 2)))
        self.assertIn("7.25", repr(result.coverage_points))
        sample["point_area"] = [0.5]
        self.assertRaises(ValueError, self.parse, body)

    def test_floor_surfaces_keep_regions_holes_and_unknown_materials(self):
        body = document()
        outer: list[list[float]] = [[0, 0], [4, 0], [4, 5], [0, 5], [0, 0]]
        inner: list[list[float]] = [[1, 1], [1, 2], [2, 2], [1, 1]]
        other: list[list[float]] = [[6, 0], [7, 0], [7, 1], [6, 0]]
        body["maps"][0]["layers"] = [
            {"layer_type": "deltas", "changelog": {"adds": {}, "changes": {}}},
            floor_layer(
                {
                    "floor_type": "wood_or_parquet",
                    "coordinates": [[outer, inner], [other]],
                },
                {"floor_type": "future_material", "coordinates": [[inner]]},
            ),
        ]
        floor = self.parse(body)
        self.assertEqual(floor.added_spaces, ())
        wood, future = present(floor.floor_types)
        self.assertIs(wood.floor_type, FloorType.WOOD_OR_PARQUET)
        first, second = wood.polygons
        self.assertEqual(tuple(map(len, first.outlines)), (4, 3))
        self.assertIn("MapPolygon(outlines=", repr(wood))
        self.assertEqual(first.outlines[1][1], MapPoint(1, 2))
        self.assertEqual(second.outlines[0][0], MapPoint(6, 0))
        self.assertEqual(future.floor_type, "future_material")
        self.assertEqual(future.polygons[0].outlines[0], first.outlines[1])
        self.assertIsNone(floor.aggregate_floor_types)

    def test_missing_floor_data_is_distinct_from_empty_reports(self):
        body = document()
        item = body["maps"][0]
        item["aggregate_floor_type"] = {"geometry": floor_geometry()}
        self.assertEqual(self.parse(body).aggregate_floor_types, ())
        self.assertIsNone(self.parse(body).floor_types)
        item["layers"] = [
            floor_layer({"floor_type": "tile", "coordinates": []})
        ]
        self.assertEqual(present(self.parse(body).floor_types)[0].polygons, ())
        item["layers"] = [floor_layer()]
        self.assertEqual(self.parse(body).floor_types, ())

    def test_invalid_surface_coordinates_cannot_become_valid_outlines(self):
        rings: list[list[list[float]]] = [
            [[0, 0], [2, 0], [0, 1], [1, 0]],
            [[0, 0], [2, 0], [0, 1], [False, 0]],
            [[0, 0], [2, float("inf")], [0, 1], [0, 0]],
            [[0, 0], [1, 2], [0, 0]],
        ]
        for ring in rings:
            body = document()
            body["maps"][0]["layers"] = [
                floor_layer({"floor_type": "carpet", "coordinates": [[ring]]})
            ]
            self.assertRaises(ValueError, self.parse, body)

    def test_coordinates_are_resolved_in_ring_order_with_separate_namespaces(
        self,
    ):
        floor = self.parse(document())
        room = floor.rooms["3"]
        zone = present(floor.zones)["3"]
        door = present(floor.doors)["3"]
        self.assertEqual(room.name, "Private room")
        self.assertEqual(
            room.outlines,
            ((MapPoint(-1.25, 0), MapPoint(3, 0), MapPoint(3, 2)),),
        )
        self.assertEqual(zone.name, "Table")
        self.assertEqual(zone.outlines[0][1], MapPoint(4, 2))
        self.assertEqual(door.points, (MapPoint(3, 0), MapPoint(3, 2)))
        self.assertEqual(door.room_ids, ("3", "4"))
        self.assertIsNone(floor.observed_zones)
        self.assertEqual(floor.keep_out_zones, {})
        self.assertEqual(floor.robot_orientation_rad, 1.5)
        self.assertEqual(floor.user_orientation_rad, 0)
        self.assertIn("name='Private room'", repr(room))
        self.assertIn("MapPoint(x=-1.25, y=0", repr(room))
        self.assertIn("version_id='revision'", repr(floor.version))
        self.assertIn("room_ids=('3', '4')", repr(door))

    def test_inferred_objects_link_to_their_room_and_each_observed_zone(self):
        body = document()
        floor = body["maps"][0]
        zone = present(floor.get("zones"))[0]
        shape = zone["geometry"]
        floor["objects"] = [
            {
                "id": "3",
                "region_id": "4",
                "object_type": "sofa",
                "geometry": shape,
            },
            {
                "id": "second",
                "region_id": "3",
                "object_type": "new",
                "geometry": shape,
            },
            {
                "id": "old",
                "region_id": "deleted",
                "object_type": "bed",
                "geometry": shape,
            },
        ]
        zone["related_objects"] = []
        floor["observed_zones"] = [
            {
                "id": "3",
                "geometry": shape,
                "extent_type": "around_sofa",
                "related_objects": ["second", "3", "old"],
            }
        ]
        result = self.parse(body)
        detected = present(result.observed_zones)["3"]
        self.assertIs(detected.extent, ZoneExtent.AROUND_SOFA)
        related = present(detected.related_objects)
        self.assertEqual(list(related), ["second", "3", "old"])
        sofa = present(related["3"])
        self.assertIs(sofa.object_type, MapObjectType.SOFA)
        self.assertEqual(sofa.room_id, "4")
        self.assertEqual(present(sofa.room).name, "Hall")
        self.assertEqual(sofa.outlines, detected.outlines)
        self.assertEqual(present(related["second"]).object_type, "new")
        self.assertIsNone(related["old"])
        self.assertNotIn("old", present(result.objects))
        self.assertEqual(present(result.zones)["3"].related_objects, {})
        self.assertIn("Hall", repr(sofa))
        self.assertIsNone(self.parse(document()).objects)

    def test_pose_ids_are_independent_of_vertices_and_preserve_order(self):
        body = document()
        item = body["maps"][0]
        item["poses2d"] = [
            {"id": "a", "coordinates": [5, 8], "ori_rad": 0},
            {"id": "b", "coordinates": [2, 4], "ori_rad": -0.75},
        ]
        item["typed_poses"] = {
            "dock_poses": {
                "geometry": {"type": "multipose", "ids": ["b", "a"]}
            },
            "start_pose": {"geometry": {"type": "pose", "id": "a"}},
            "end_pose": {"geometry": {"type": "multipose", "ids": []}},
        }
        floor = self.parse(body)
        self.assertEqual(
            floor.dock_poses,
            (MapPose(MapPoint(2, 4), -0.75), MapPose(MapPoint(5, 8), 0)),
        )
        self.assertEqual(floor.start_poses, (present(floor.dock_poses)[1],))
        self.assertEqual(floor.end_poses, ())
        self.assertIsNone(self.parse(document()).dock_poses)
        self.assertIn("-0.75", repr(floor.dock_poses))

    def test_dangling_pose_cannot_use_point_coordinates(self):
        body = document()
        body["maps"][0]["typed_poses"] = {
            "dock_poses": {"geometry": {"type": "multipose", "ids": ["a"]}}
        }
        self.assertRaises(ValueError, self.parse, body)

    def test_multiple_rings_and_revision_local_point_ids(self):
        body = document()
        previous = document()["maps"][0]
        previous["map_header"]["version"] = "old"
        previous["points2d"][0]["coordinates"] = [99, 99]
        body["maps"].insert(0, previous)
        body["maps"][1]["regions"][0]["geometry"]["ids"].append(
            ["b", "d", "c", "b"]
        )
        first, second = self.parse(body).rooms["3"].outlines
        self.assertEqual(first[1], MapPoint(3, 0))
        self.assertEqual(
            second, (MapPoint(3, 0), MapPoint(4, 2), MapPoint(3, 2))
        )

    def test_missing_or_duplicate_revision_cannot_select_a_different_floor(
        self,
    ):
        for key in ("id", "version"):
            body = document()
            body["maps"][0]["map_header"][key] = "other"
            self.assertRaises(ValueError, self.parse, body)
        body = document()
        body["maps"] *= 2
        self.assertRaises(ValueError, self.parse, body)

    def test_duplicate_and_dangling_references_are_rejected(self):
        for collection in ("regions", "points2d", "doors", "zones"):
            body = document()
            value = present(
                cast("dict[str, object]", cast("object", body["maps"][0])).get(
                    collection
                )
            )
            assert isinstance(value, list)
            items = cast("list[object]", value)
            items *= 2
            with (
                self.subTest(collection=collection),
                self.assertRaises(ValueError),
            ):
                self.parse(body)
        body = document()
        present(body["maps"][0].get("doors"))[0]["region1"] = "missing"
        self.assertRaises(ValueError, self.parse, body)
        for ring in (
            ["a", "b", "a"],
            ["a", "b", "c", "d"],
            ["a", "b", "private-key", "a"],
        ):
            body = document()
            body["maps"][0]["regions"][0]["geometry"]["ids"] = [ring]
            with self.assertRaises(ValueError) as failed:
                self.parse(body)
            self.assertNotIn("private-key", str(failed.exception))

    def test_bad_measurements_do_not_create_plausible_coordinates(self):
        for pair in ([True, 0], [0, float("nan")], ["3", 0], [0]):
            body = document()
            body["maps"][0]["points2d"][0]["coordinates"] = cast(
                "list[float]", cast("object", pair)
            )
            self.assertRaises(ValueError, self.parse, body)

    def test_map_header_mission_provenance_is_parsed(self):
        body = document()
        header = body["maps"][0]["map_header"]
        header.update(
            {
                "mission_id": "run-7",
                "nmssn": 7,
                "create_time": 1700000000,
            }
        )
        floor = self.parse(body)
        self.assertEqual(floor.mission_id, "run-7")
        self.assertEqual(floor.mission_number, 7)
        self.assertEqual(
            floor.created_at, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
        )
        run = floor.run_layers
        self.assertEqual(run.mission_id, "run-7")
        self.assertEqual(run.mission_number, 7)
        self.assertEqual(run.created_at, floor.created_at)
        saved = floor.floor
        self.assertEqual(saved.rooms, floor.rooms)
        self.assertEqual(saved.version, floor.version)
        self.assertFalse(hasattr(saved, "coverage"))

    def test_multipass_dirt_is_independent_of_dirt(self):
        body = document()
        body["maps"][0]["layers"] = [
            {
                "layer_type": "dirt",
                "geometry": {
                    "type": "multipoint2d",
                    "coordinates": [[0, 0]],
                    "point_area": [0.2, 0.3],
                },
            },
            {
                "layer_type": "multipass_dirt",
                "geometry": {
                    "type": "multipoint2d",
                    "coordinates": [[1, 2], [1, 2]],
                    "point_area": [0.4, 0.5],
                },
            },
        ]
        floor = self.parse(body)
        self.assertEqual(present(floor.dirt_points).points, (MapPoint(0, 0),))
        multipass = present(floor.multipass_dirt_points)
        self.assertEqual(multipass.points, (MapPoint(1, 2),) * 2)
        self.assertEqual(
            (multipass.point_width, multipass.point_height), (0.4, 0.5)
        )
        self.assertEqual(floor.run_layers.multipass_dirt_points, multipass)
        self.assertIsNone(self.parse(document()).multipass_dirt_points)


def mission_with_visits(
    *,
    version: MapVersion | None = None,
    mission_id: str = "run-7",
    number: int = 7,
):
    if version is None:
        version = MapVersion("floor", "revision")
    return parse_mission_history(
        [
            {
                **MISSION,
                "nMssn": number,
                "missionId": mission_id,
                "startTime": 0,
                "pmaps": [{version.map_id: version.version_id}],
                "timeline": {
                    "finEvents": [
                        {
                            "type": "room",
                            "ts": 10,
                            "ets": 20,
                            "room": {
                                "pmapId": version.map_id,
                                "pmapvId": version.version_id,
                                "rid": "3",
                                "status": 0,
                            },
                        },
                        {
                            "type": "room",
                            "ts": 30,
                            "ets": 40,
                            "room": {
                                "pmapId": version.map_id,
                                "pmapvId": version.version_id,
                                "rid": "4",
                                "status": 5,
                            },
                        },
                        {
                            "type": "zone",
                            "ts": 50,
                            "ets": 60,
                            "zone": {
                                "pmapId": version.map_id,
                                "pmapvId": version.version_id,
                                "zid": "3",
                                "status": 7,
                            },
                        },
                    ]
                },
            }
        ],
        robot_id="private-unit",
    )[0]


class MissionRunJoin(unittest.TestCase):
    def parse(self, body: SpatialDocument):
        return parse_map_geometry(
            body,
            robot_id="private-unit",
            version=MapVersion("floor", "revision"),
        )

    def test_matching_header_joins_run_layers_and_unfinished_areas(self):
        body = document()
        header = body["maps"][0]["map_header"]
        header.update(
            {
                "mission_id": "run-7",
                "nmssn": 7,
                "create_time": 1700000000,
            }
        )
        body["maps"][0]["layers"] = [
            {
                "layer_type": "dirt",
                "geometry": {
                    "type": "multipoint2d",
                    "coordinates": [[1, 2]],
                    "point_area": [0.2, 0.2],
                },
            },
            {
                "layer_type": "multipass_dirt",
                "geometry": {
                    "type": "multipoint2d",
                    "coordinates": [[3, 4]],
                    "point_area": [0.2, 0.2],
                },
            },
        ]
        floor = self.parse(body)
        mission = mission_with_visits()
        joined = join_mission_run(mission, floor)
        self.assertIs(joined.association, MissionMapAssociation.MATCHED)
        self.assertEqual(joined.floor, floor.floor)
        self.assertEqual(joined.run, floor.run_layers)
        first, second = present(joined.missed_areas)
        self.assertEqual((first.kind, first.area_id), (AreaType.ROOM, "4"))
        self.assertEqual(
            (first.name, first.polygon), ("Hall", floor.rooms["4"])
        )
        self.assertEqual([v.status for v in first.visits], [VisitStatus.ERROR])
        self.assertEqual((second.kind, second.area_id), (AreaType.ZONE, "3"))
        self.assertEqual(
            (second.name, second.polygon), ("Table", present(floor.zones)["3"])
        )
        self.assertEqual(
            [v.status for v in second.visits], [VisitStatus.SKIPPED]
        )

    def test_mismatched_or_unidentified_header_keeps_floor_without_run_layers(
        self,
    ):
        body = document()
        body["maps"][0]["map_header"].update(
            {"mission_id": "run-7", "nmssn": 7}
        )
        floor = self.parse(body)
        mission = mission_with_visits()
        wrong_id = replace(mission, mission_id="other-run")
        wrong_number = replace(mission, number=8)
        body_without_header = self.parse(document())
        for candidate, expected in (
            (wrong_id, MissionMapAssociation.MISMATCHED),
            (wrong_number, MissionMapAssociation.MISMATCHED),
            (mission, MissionMapAssociation.MATCHED),
        ):
            with self.subTest(expected=expected, mission=candidate.mission_id):
                joined = join_mission_run(candidate, floor)
                self.assertIs(joined.association, expected)
                self.assertEqual(joined.floor, floor.floor)
                if expected is MissionMapAssociation.MATCHED:
                    self.assertEqual(joined.run, floor.run_layers)
                else:
                    self.assertIsNone(joined.run)
        unidentified = join_mission_run(mission, body_without_header)
        self.assertIs(
            unidentified.association, MissionMapAssociation.UNIDENTIFIED
        )
        self.assertEqual(unidentified.floor, body_without_header.floor)
        self.assertIsNone(unidentified.run)
        self.assertEqual(
            unidentified.missed_areas,
            present(join_mission_run(mission, floor).missed_areas),
        )

    def test_unreferenced_revision_is_not_joined(self):
        body = document()
        body["maps"][0]["map_header"].update(
            {"mission_id": "run-7", "nmssn": 7}
        )
        floor = self.parse(body)
        mission = mission_with_visits(version=MapVersion("floor", "other"))
        joined = join_mission_run(mission, floor)
        self.assertIs(joined.association, MissionMapAssociation.MISMATCHED)
        self.assertIsNone(joined.run)
        self.assertIsNone(joined.missed_areas)
        self.assertEqual(joined.floor, floor.floor)

    def test_missing_or_empty_timeline_distinguishes_unknown_from_no_misses(
        self,
    ):
        body = document()
        body["maps"][0]["map_header"].update(
            {"mission_id": "run-7", "nmssn": 7}
        )
        floor = self.parse(body)
        no_timeline = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 7,
                    "missionId": "run-7",
                    "startTime": 0,
                    "pmaps": [{"floor": "revision"}],
                }
            ],
            robot_id="private-unit",
        )[0]
        self.assertIsNone(join_mission_run(no_timeline, floor).missed_areas)
        empty = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 7,
                    "missionId": "run-7",
                    "startTime": 0,
                    "pmaps": [{"floor": "revision"}],
                    "timeline": {"finEvents": []},
                }
            ],
            robot_id="private-unit",
        )[0]
        self.assertEqual(join_mission_run(empty, floor).missed_areas, ())


class GeometryRequests(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.login: LoginResponse | None = None
        self.responses: dict[str, object]
        self.paths: list[bytes]
        self.body: SpatialDocument
        self.map_status: int
        self.map_status_for: dict[str, int]
        self.rendered_status: int
        self.rendered_body: dict[str, object]
        self.rendered_requests: list[httpx2.URL]
        self.client: RoombaCloudClient
        self.robot: AccountRobot
        self.other: AccountRobot

    @override
    async def asyncSetUp(self) -> None:
        responses = cast(
            "dict[str, object]",
            json.loads(
                (
                    Path(__file__).parents[1] / "examples" / "responses.json"
                ).read_text()
            ),
        )
        self.responses = responses
        self.paths = []
        self.body = document()
        self.map_status = 200
        self.map_status_for = {}
        self.rendered_status = 200
        self.rendered_body = {}
        self.rendered_requests = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/spatial/rendered"):
                self.assertEqual(request.method, "GET")
                self.assertEqual(request.url.host, "private.example")
                self.assertIn("authorization", request.headers)
                self.rendered_requests.append(request.url)
                return httpx2.Response(
                    self.rendered_status, json=self.rendered_body
                )
            if request.url.path.endswith("/umf"):
                self.assertEqual(request.method, "GET")
                self.assertEqual(request.url.host, "private.example")
                self.assertIn("authorization", request.headers)
                self.paths.append(request.url.raw_path)
                status = self.map_status
                for part, override_status in self.map_status_for.items():
                    if part in request.url.path:
                        status = override_status
                        break
                return httpx2.Response(status, json=self.body)
            if request.url.path == "/v2/login" and self.login is not None:
                return httpx2.Response(200, json=self.login)
            return httpx2.Response(200, json=responses[request.url.path])

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        self.client = await self.enterAsyncContext(
            RoombaCloudClient(
                "demo@example.org",
                "offline",
                http=http,
                app=AppInfo("test-app", "7.18.0", "en", "test"),
            )
        )
        self.robot, self.other = await self.client.robots()

    async def refresh_maps(
        self, robot: AccountRobot, level: int | None
    ) -> AccountRobot:
        self.login = login_response()
        self.login["robots"] = {
            robot.robot_id: {
                "sku": robot.sku,
                "password": "dummy",
                "svcDeplId": "demo",
                "cap": {} if level is None else {"maps": level},
            }
        }
        (current,) = await self.client.robots(refresh=True)
        return current

    async def test_reported_new_rooms_and_extensions(self) -> None:
        # Constructed from Classic AddedSpaceDecoder.
        extension: list[list[float]] = [[3, 0], [3, 1], [4, 1], [3, 0]]
        self.body["maps"][0]["layers"] = [
            {
                "layer_type": "deltas",
                "changelog": {
                    "adds": {"regions": ["4"]},
                    "changes": {
                        "regions": [
                            {
                                "id": "3",
                                "change_type": "adds",
                                "geometry": {
                                    "type": "multipolygon2d",
                                    "coordinates": [[extension]],
                                },
                            }
                        ]
                    },
                },
            }
        ]
        geometry = await self.client.map_geometry(
            self.robot, MapVersion("floor", "revision")
        )
        room, extra = present(geometry.run_layers.added_spaces)
        self.assertTrue(room.is_new_room)
        self.assertEqual(room.room_id, "4")
        self.assertIs(room.polygons[0], geometry.rooms["4"])
        self.assertFalse(extra.is_new_room)
        self.assertEqual(extra.room_id, "3")
        self.assertEqual(extra.polygons[0].area, 0.5)

    async def test_visual_debris_on_a_mission_revision(self) -> None:
        # Constructed from Classic VisualDebrisDecoder.
        item = self.body["maps"][0]
        item["map_header"]["nmssn"] = 42
        item["layers"] = [
            {
                "layer_type": "visual_debris",
                "detections": [
                    {
                        "id": "speck",
                        "geometry": {
                            "type": "polygon2d",
                            "coordinates": [[[0, 0], [2, 0], [0, 1], [0, 0]]],
                        },
                        "classifications": [
                            {"type": "dry_debris", "score": 87}
                        ],
                    }
                ],
            }
        ]
        geometry = await self.client.map_geometry(
            self.robot, MapVersion("floor", "revision")
        )
        (detection,) = present(geometry.visual_debris)
        self.assertEqual(detection.detection_id, "speck")
        self.assertEqual(detection.polygon.area, 1)
        (classification,) = detection.classifications
        self.assertIs(classification.kind, DebrisType.DRY_DEBRIS)
        self.assertEqual(classification.score, 87)
        self.assertIsNone(geometry.dirt_points)
        self.assertIs(
            geometry.run_layers.visual_debris, geometry.visual_debris
        )
        self.assertIn("score=87", repr(detection))
        self.assertIn("speck", repr(detection))

    async def test_mapped_events_keep_identity_and_order_on_one_revision(self):
        event: EscapeFields = {"event": "start_stuck", "pose": [-8.25, 2, 0]}
        hazard: HazardFields = {
            "id": "private-hazard",
            "ml_event_id": "private-event",
            "geometry": {
                "type": "polygon2d",
                "coordinates": [[[0, 0], [2, 0], [0, 1], [0, 0]]],
            },
        }
        self.body["maps"][0]["layers"] = [
            {
                "layer_type": "hazards",
                "list": [hazard, {**hazard, "id": "second"}],
            },
            {
                "layer_type": "tmp_rideup",
                "geometry": {"type": "pose2d_concise", "list": [[0, 1, -0.5]]},
            },
            {
                "layer_type": "escape_events",
                "geometry": {
                    "type": "pose2dconcise_event",
                    "list": [
                        event,
                        {"event": "future", "pose": [2, 0, 0.5]},
                        event,
                    ],
                },
            },
        ]
        floor = await self.client.map_geometry(
            self.robot, MapVersion("floor", "revision")
        )
        first, second = present(floor.hazards)
        self.assertEqual(first.hazard_id, "private-hazard")
        self.assertEqual(first.event_id, "private-event")
        self.assertEqual(second.event_id, first.event_id)
        self.assertEqual(
            first.polygon.outlines,
            ((MapPoint(0, 0), MapPoint(2, 0), MapPoint(0, 1)),),
        )
        stuck, future, again = present(floor.escape_events)
        self.assertEqual(stuck, again)
        self.assertIs(stuck.kind, EscapeEventType.START_STUCK)
        self.assertEqual(stuck.pose, MapPose(MapPoint(-8.25, 2), 0))
        self.assertEqual(future.kind, "future")
        self.assertEqual(floor.ride_up_poses, (MapPose(MapPoint(0, 1), -0.5),))
        self.assertIn("hazard_id='private-hazard'", repr(first))
        self.assertIn("pose=MapPose(position=MapPoint(x=-8.25", repr(stuck))
        self.assertNotIn("object at 0x", repr((first, stuck.pose)))
        self.assertIn("private", repr((floor, first, second)))
        self.assertIn("-8.25", repr(stuck))
        self.assertEqual(len(self.paths), 1)

    async def test_incomplete_hazard_fails_without_exposing_identifiers(self):
        self.body["maps"][0]["layers"] = [
            {
                "layer_type": "hazards",
                "list": [
                    {
                        "id": "private-id",
                        "ml_event_id": "",
                        "geometry": {"type": "polygon2d", "coordinates": []},
                    }
                ],
            }
        ]
        with self.assertRaises(RoombaCloudServiceError) as failed:
            await self.client.map_geometry(
                self.robot, MapVersion("floor", "revision")
            )
        self.assertNotIn("private-id", str(failed.exception))

    async def test_active_geometry_and_committed_user_geometry(self) -> None:
        # Constructed with the distinct revision roles from a Sapphire map.
        self.responses["/v1/downstairs/pmaps"] = [
            {
                "pmap_id": "floor",
                "active_pmapv_id": "revision",
                "user_pmapv_id": "edited",
                "robot_pmapv_id": "revision",
                "visible": True,
                "active_pmapv_details": {
                    "map_header": {"user_orientation_rad": 1.5},
                    "active_pmapv": {
                        "pmap_id": "floor",
                        "pmapv_id": "revision",
                        "creator": "robot",
                        "proc_state": "OK_Processed",
                        "last_user_pmapv_id": "edited",
                    },
                },
            }
        ]
        old = document()["maps"][0]
        old["map_header"]["version"] = "edited"
        old["regions"][0]["name"] = "Earlier"
        self.body["maps"].append(old)
        (floor,) = await self.client.smart_maps(self.robot)
        self.assertIs(floor.visible, True)
        self.assertEqual(floor.robot_map_version_id, "revision")
        self.assertEqual(floor.last_user_map_version_id, "edited")
        active = present(floor.active_revision)
        self.assertEqual(
            (active.map_id, active.version_id), ("floor", "revision")
        )
        self.assertIs(active.creator, MapCreator.ROBOT)
        self.assertIs(active.processing_state, MapProcessingState.PROCESSED)
        current = await self.client.map_geometry(self.robot, floor)
        committed = await self.client.map_geometry(
            self.robot, MapVersion("floor", present(floor.user_map_version_id))
        )
        self.assertEqual(current.rooms["3"].name, "Private room")
        self.assertEqual(committed.rooms["3"].name, "Earlier")
        self.assertEqual(floor.user_orientation_rad, 1.5)
        self.assertEqual(current.user_orientation_rad, 0)
        self.assertEqual(
            self.paths,
            [
                b"/v1/downstairs/pmaps/floor/versions/revision/umf",
                b"/v1/downstairs/pmaps/floor/versions/edited/umf",
            ],
        )

    async def test_active_and_visited_revisions_use_the_same_scoped_route(
        self,
    ):
        (floor,) = await self.client.smart_maps(self.robot)
        (mission,) = await self.client.mission_history(self.robot)
        visit = present(mission.room_visits)[0]
        active = await self.client.map_geometry(self.robot, floor)
        visited = await self.client.map_geometry(self.robot, visit.version)
        self.assertEqual(active, visited)
        self.assertEqual(visited.robot_id, self.robot.robot_id)
        self.assertEqual(visited.rooms[visit.room_id].name, "Private room")
        self.assertEqual(
            self.paths,
            [b"/v1/downstairs/pmaps/floor/versions/revision/umf"] * 2,
        )
        with self.assertRaises(ValueError):
            await self.client.map_geometry(self.other, floor)
        self.assertEqual(len(self.paths), 2)

    async def test_historical_command_targets_without_visits(self) -> None:
        # Constructed start and skip reports on the same archived floor.
        start: CommandPayload = {
            "command": "start",
            "favorite_id": "morning",
            "robot_id": "downstairs",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"type": "rid", "region_id": "3"}],
        }
        skip: CommandPayload = {
            "command": "skip",
            "pmap_id": "floor",
            "pmapv_id": "revision",
            "regions": [{"type": "rid", "region_id": "4"}],
        }
        record: HistoryRecord = {
            **MISSION,
            "cmd": start,
            "timeline": {
                "finEvents": [
                    {"type": "cmd", "ts": 20, "cmd": skip},
                    {
                        "type": "cmd",
                        "ts": 25,
                        "cmd": {**skip, "robot_id": "upstairs"},
                    },
                ]
            },
        }
        (mission,) = parse_mission_history([record], robot_id="downstairs")
        version = MapVersion("floor", "revision")
        geometry = await self.client.map_geometry(self.robot, version)
        detail = await self.client.mission_detail(
            self.robot, mission, geometries={version: geometry}
        )
        command = present(detail.command)
        self.assertEqual(command.favorite_id, "morning")
        self.assertEqual(present(command.targets)[0].name, "Private room")
        event, other = present(detail.command_events)
        self.assertEqual(present(event.command.targets)[0].name, "Hall")
        self.assertIsNone(present(other.command.targets)[0].name)
        _ = await self.client.mission_detail(
            self.robot, detail, resolve_names="historical"
        )
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/revision/umf"]
        )

    async def test_historical_names_without_cleaning_visits(self) -> None:
        # Lewis travel and crossing fields plus a Ruby polygon on the same map.
        version: MapVersionFields = {"pmapId": "floor", "pmapvId": "revision"}
        record: HistoryRecord = {
            **MISSION,
            "timeline": {
                "finEvents": [
                    {
                        "type": "disc",
                        "ts": 0,
                        "ets": 2,
                        "disc": {**version, "rid": "4"},
                    },
                    {
                        "type": "travel",
                        "ts": 2,
                        "ets": 6,
                        "travel": {**version, "dest": "zone", "zid": "3"},
                    },
                    {
                        "type": "traversal",
                        "ts": 3,
                        "ets": 5,
                        "traversal": {**version, "type": "region", "rid": "3"},
                    },
                    {
                        "type": "poly",
                        "ts": 6,
                        "ets": 8,
                        "poly": {**version, "rid": "4", "polyid": "1"},
                    },
                ]
            },
        }
        (mission,) = parse_mission_history([record], robot_id="downstairs")
        detail = await self.client.mission_detail(
            self.robot, mission, resolve_names="historical", smart_maps=()
        )
        self.assertEqual(detail.visits, ())
        discovery, interval = present(detail.intervals)
        self.assertEqual(present(discovery.discovered_room).name, "Hall")
        (crossing,) = present(detail.room_traversals)
        (polygon,) = present(detail.target_visits)
        self.assertEqual(present(interval.travel).name, "Table")
        self.assertIs(crossing.trip, interval)
        self.assertEqual(crossing.name, "Private room")
        self.assertEqual(
            polygon.target,
            PolygonTarget(
                MapVersion("floor", "revision"), "1", None, "4", "Hall"
            ),
        )
        _ = await self.client.mission_detail(
            self.robot, detail, resolve_names="historical"
        )
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/revision/umf"]
        )

    async def test_history_uses_only_supplied_geometry_without_persistent_support(
        self,
    ) -> None:
        # The saved history still refers to a room and zone after refresh.
        version = MapVersion("floor", "revision")
        geometry = await self.client.map_geometry(self.robot, version)
        self.paths.clear()
        for code in (1, 2, 4, 0, None):
            with self.subTest(maps=code):
                current = await self.refresh_maps(self.robot, code)
                (job,) = await self.client.mission_history(
                    self.robot, resolve_names="historical"
                )
                self.assertEqual(
                    [v.name for v in present(job.visits)], [None, None]
                )
                unresolved = await self.client.mission_detail(
                    self.robot, job, resolve_names="historical", smart_maps=()
                )
                self.assertIsNone(present(unresolved.room_visits)[0].name)
                detail = await self.client.mission_detail(
                    current,
                    job,
                    resolve_names="historical",
                    geometries={version: geometry},
                )
                self.assertEqual(
                    [v.name for v in present(detail.visits)],
                    ["Private room", "Table"],
                )
                self.assertEqual(self.paths, [])

    async def test_historical_names_use_one_read_per_missing_revision(self):
        version = MapVersion("floor", "revision")
        geometry = await self.client.map_geometry(self.robot, version)
        self.paths.clear()
        rows = cast(
            "list[HistoryRecord]",
            self.responses["/v1/downstairs/missionhistory"],
        )
        older = cast("HistoryRecord", json.loads(json.dumps(rows[0])))
        older["nMssn"] = 41
        assert "timeline" in older and older["timeline"] is not None
        timeline = older["timeline"]
        assert "finEvents" in timeline
        for event in timeline["finEvents"]:
            if event["type"] == "room":
                assert "room" in event
                event["room"]["pmapvId"] = "older"
            elif event["type"] == "zone":
                assert "zone" in event
                event["zone"]["pmapvId"] = "older"
        rows.extend([older, {**older, "nMssn": 40}])
        self.body["maps"][0]["map_header"]["version"] = "older"
        present(self.body["maps"][0].get("zones"))[0]["name"] = "Old table"
        jobs = await self.client.mission_history(
            self.robot, resolve_names="historical"
        )
        self.assertEqual(
            [[v.name for v in present(job.visits)] for job in jobs],
            [
                ["Kitchen", "Table"],
                ["Private room", "Old table"],
                ["Private room", "Old table"],
            ],
        )
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/older/umf"]
        )

        self.paths.clear()
        summary = await self.client.area_history(
            self.robot, geometries={version: geometry}
        )
        self.assertEqual(
            [room.name for room in summary.rooms], ["Private room", None]
        )
        self.assertEqual(
            [zone.name for zone in summary.zones], ["Table", None]
        )
        self.assertEqual(self.paths, [])

        archived = await self.client.mission_history(
            self.robot,
            resolve_names="historical",
            smart_maps=(),
            geometries={version: geometry},
        )
        self.assertEqual(
            [[v.name for v in present(job.visits)] for job in archived],
            [
                ["Private room", "Table"],
                ["Private room", "Old table"],
                ["Private room", "Old table"],
            ],
        )
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/older/umf"]
        )

    async def test_missing_history_revision_keeps_visits_without_names(self):
        self.map_status = 404
        (job,) = await self.client.mission_history(
            self.robot, resolve_names="historical", smart_maps=[]
        )
        self.assertEqual([v.name for v in present(job.visits)], [None, None])
        self.assertEqual(len(self.paths), 1)
        self.map_status = 503
        with self.assertRaises(CloudResponseError):
            await self.client.mission_history(
                self.robot, resolve_names="historical", smart_maps=[]
            )

    async def test_map_history_reuses_revisions_across_missions(self) -> None:
        previous = document()["maps"][0]
        previous["map_header"].update({"version": "old", "nmssn": 41})
        self.body["maps"].append(previous)
        self.body["maps"][0]["map_header"]["nmssn"] = 42
        self.responses["/v1/downstairs/missionhistory"] = [
            {**MISSION, "nMssn": 42, "pmaps": [{"floor": "revision"}]},
            {
                **MISSION,
                "nMssn": 41,
                "pmaps": [{"floor": "revision"}, {"floor": "old"}],
            },
        ]
        snapshots = self.client.map_history(self.robot)
        first = await anext(snapshots)
        self.assertEqual(first.mission_number, 42)
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/revision/umf"]
        )
        (second,) = [item async for item in snapshots]
        self.assertEqual(second.mission_number, 41)
        self.assertEqual(
            self.paths[-1], b"/v1/downstairs/pmaps/floor/versions/old/umf"
        )
        self.assertEqual(len(self.paths), 2)
        history = await self.client.mission_history(self.robot)
        self.paths.clear()
        reused = self.client.map_history(
            self.robot,
            iter(history),
            geometries={first.version: first, second.version: second},
        )
        current, old = [item async for item in reused]
        self.assertIs(current, first)
        self.assertIs(old, second)
        self.assertEqual(self.paths, [])

    async def test_mission_maps_fetch_each_revision_once_and_match_visits(
        self,
    ):
        row = cast(
            "list[HistoryRecord]",
            self.responses["/v1/downstairs/missionhistory"],
        )[0]
        row["pmaps"] = [
            {"floor": "old"},
            {"floor": "revision"},
            {"floor": "old"},
        ]
        row["pmaps_robot"] = [{"floor": "robot-only"}]
        previous = document()["maps"][0]
        previous["map_header"]["version"] = "old"
        previous["regions"][0]["name"] = "Earlier"
        self.body["maps"].append(previous)
        (mission,) = await self.client.mission_history(self.robot)
        with self.assertRaises(ValueError):
            await self.client.mission_maps(self.other, mission)
        maps = present(await self.client.mission_maps(self.robot, mission))
        self.assertEqual(
            list(maps),
            [MapVersion("floor", "old"), MapVersion("floor", "revision")],
        )
        result = await self.client.mission_map(
            self.robot, mission, geometries=maps
        )
        detail = await self.client.mission_detail(
            self.robot, mission, geometries=maps
        )
        self.assertEqual(
            [visit.name for visit in present(detail.visits)],
            ["Private room", "Table"],
        )
        old, current, repeated = present(result.revisions)
        self.assertIs(old, repeated)
        self.assertIs(old.geometry, maps[MapVersion("floor", "old")])
        self.assertIs(current.geometry, maps[MapVersion("floor", "revision")])
        visit = present(mission.room_visits)[0]
        self.assertEqual(
            maps[visit.version].rooms[visit.room_id].name, "Private room"
        )
        self.assertEqual(
            maps[present(mission.maps)[0]].rooms["3"].name, "Earlier"
        )
        self.assertEqual(
            self.paths,
            [
                b"/v1/downstairs/pmaps/floor/versions/old/umf",
                b"/v1/downstairs/pmaps/floor/versions/revision/umf",
            ],
        )

    async def test_missing_and_empty_mission_maps_do_not_fetch_a_static_id(
        self,
    ):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id": "static",
        }
        self.responses["/v1/upstairs/missionhistory"] = [
            row,
            {**row, "pmaps": []},
        ]
        missing, empty = await self.client.mission_history(self.other)
        self.assertTrue(missing.has_associated_map)
        self.assertIsNone(await self.client.mission_maps(self.other, missing))
        self.assertEqual(await self.client.mission_maps(self.other, empty), {})
        self.assertEqual(self.paths, [])

    async def test_mission_map_rendered_route_preserves_request_only_id(self):
        png = b"\x89PNG\r\n\x1a\nconstruct" + b"ed-image-bytes"
        self.rendered_body = {
            "map_id": "stored-map",
            "image": base64.b64encode(png).decode("ascii"),
            "maxWidth": 320,
            "maxHeight": 240,
            "renderedLayers": ["coverage"],
            "wifiBadRegions": 2,
            "wifiLegendMetadata": {"colors": ["green"]},
        }
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id": "stored-map",
            "map_id_req": "request-only",
        }
        (mission,) = parse_mission_history([row], robot_id=self.other.robot_id)
        result = await self.client.mission_map(
            self.other, mission, width=320, height=240
        )
        self.assertIs(result.route, MissionMapRoute.STATIC_RENDERED)
        self.assertEqual(result.map_id, "stored-map")
        self.assertEqual(result.static_map_id, "stored-map")
        self.assertEqual(result.requested_static_map_id, "request-only")
        self.assertIsNone(result.status_code)
        rendered = present(result.rendered)
        self.assertEqual(rendered.map_id, "stored-map")
        self.assertIs(rendered.kind, MissionMapKind.CLEAN)
        self.assertEqual((rendered.max_width, rendered.max_height), (320, 240))
        self.assertEqual(rendered.image, png)
        self.assertEqual(rendered.rendered_layers, ("coverage",))
        self.assertEqual(rendered.wifi_bad_regions, 2)
        self.assertEqual(
            dict(present(rendered.wifi_legend_metadata)),
            {"colors": ["green"]},
        )
        self.assertIn("stored-map", repr(result))
        self.assertIn("request-only", repr(result))
        self.assertIn("stored-map", repr(rendered))
        request = self.rendered_requests[0]
        self.assertEqual(request.path, "/v1/map/stored-map/spatial/rendered")
        self.assertEqual(
            dict(request.params),
            {
                "maxWidth": "320",
                "maxHeight": "240",
                "includeLayer": "",
                "excludeLayer": "",
                "ignoreInvalidLayers": "true",
                "app_id": "test-app",
            },
        )

    async def test_mission_map_wifi_rendered_route_uses_wifi_layers(self):
        self.rendered_body = {
            "map_id": "stored-map",
            "image": base64.b64encode(b"example-wifi-image").decode("ascii"),
            "maxWidth": 100,
            "maxHeight": 80,
            "renderedLayers": ["wifi", "wifiLegend"],
            "wifiBadRegions": 0,
        }
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id": "stored-map",
        }
        (mission,) = parse_mission_history([row], robot_id=self.other.robot_id)
        result = await self.client.mission_map(
            self.other,
            mission,
            width=100,
            height=80,
            kind=MissionMapKind.WIFI,
        )
        rendered = present(result.rendered)
        self.assertIs(rendered.kind, MissionMapKind.WIFI)
        self.assertEqual(rendered.wifi_bad_regions, 0)
        self.assertIsNone(rendered.wifi_legend_metadata)
        self.assertEqual(
            dict(self.rendered_requests[0].params),
            {
                "maxWidth": "100",
                "maxHeight": "80",
                "includeLayer": "wifi",
                "excludeLayer": "wifiLegend",
                "ignoreInvalidLayers": "false",
                "app_id": "test-app",
            },
        )

    async def test_mission_map_follows_refreshed_map_support(self) -> None:
        robot = self.robot
        static = await self.refresh_maps(robot, 2)
        self.body["maps"][0]["map_header"].update(
            {"id": "v4-selected", "mission_id": "run-1", "nmssn": 1}
        )
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "missionId": "run-1",
            "startTime": 0,
            "map_id": "stored-rendered",
            "map_id_req": "request-only",
            "v4maps": ["first-v4", "v4-selected"],
            "pmaps": [{"floor": "revision"}],
        }
        (mission,) = parse_mission_history([row], robot_id=robot.robot_id)
        result = await self.client.mission_map(robot, mission)
        self.assertIs(result.route, MissionMapRoute.STATIC_UMF)
        self.assertEqual(result.map_id, "v4-selected")
        self.assertEqual(result.static_map_id, "stored-rendered")
        self.assertEqual(result.requested_static_map_id, "request-only")
        self.assertEqual(result.static_v4_map_ids, ("first-v4", "v4-selected"))
        self.assertEqual(
            present(result.geometry).version,
            MapVersion("v4-selected", "revision"),
        )
        self.assertIsNone(result.revisions)
        self.assertIsNone(result.rendered)
        joined = present(result.run)
        self.assertIs(joined.association, MissionMapAssociation.MATCHED)
        self.assertEqual(joined.floor, present(result.geometry).floor)
        self.assertEqual(joined.run, present(result.geometry).run_layers)
        self.assertIsNone(joined.missed_areas)
        self.assertEqual(result.runs, (joined,))
        self.assertEqual(self.paths, [b"/v1/v4maps/v4-selected/umf"])
        self.assertEqual(self.rendered_requests, [])

        self.body = document()
        self.paths.clear()
        _ = await self.refresh_maps(static, 3)
        restored = await self.client.mission_map(static, mission)
        self.assertIs(restored.route, MissionMapRoute.PERSISTENT)
        (revision,) = present(restored.revisions)
        self.assertEqual(revision.version, MapVersion("floor", "revision"))
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/revision/umf"]
        )
        self.assertEqual(self.rendered_requests, [])

    async def test_mission_map_persistent_route_preserves_revisions(self):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id": "stored-rendered",
            "map_id_req": "request-only",
            "v4maps": ["ignored-v4"],
            "pmaps": [
                {"floor": "revision"},
                {"floor": "missing"},
                {"floor": "revision"},
            ],
        }
        self.map_status_for = {"versions/missing/umf": 400}
        (mission,) = parse_mission_history([row], robot_id=self.robot.robot_id)
        result = await self.client.mission_map(self.robot, mission)
        self.assertIs(result.route, MissionMapRoute.PERSISTENT)
        self.assertIsNone(result.map_id)
        self.assertEqual(result.static_map_id, "stored-rendered")
        self.assertEqual(result.requested_static_map_id, "request-only")
        self.assertEqual(result.static_v4_map_ids, ("ignored-v4",))
        self.assertIsNone(result.geometry)
        self.assertIsNone(result.rendered)
        revisions = present(result.revisions)
        self.assertEqual(
            [revision.version for revision in revisions],
            [
                MapVersion("floor", "revision"),
                MapVersion("floor", "missing"),
                MapVersion("floor", "revision"),
            ],
        )
        self.assertEqual(
            present(revisions[0].geometry).rooms["3"].name, "Private room"
        )
        self.assertIsNone(revisions[1].geometry)
        self.assertEqual(revisions[1].status_code, 400)
        self.assertEqual(revisions[0], revisions[2])
        self.assertEqual(
            self.paths,
            [
                b"/v1/downstairs/pmaps/floor/versions/revision/umf",
                b"/v1/downstairs/pmaps/floor/versions/missing/umf",
            ],
        )
        joined = present(revisions[0].run)
        self.assertIs(joined.association, MissionMapAssociation.UNIDENTIFIED)
        self.assertIsNone(joined.run)
        self.assertEqual(result.runs, (joined, joined))

    async def test_mission_map_joins_persistent_revisions_to_matching_run(
        self,
    ):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 42,
            "missionId": "run-42",
            "startTime": 0,
            "pmaps": [{"floor": "revision"}, {"floor": "missing"}],
            "timeline": {"finEvents": []},
        }
        self.body["maps"][0]["map_header"].update(
            {"mission_id": "run-42", "nmssn": 42}
        )
        self.map_status_for = {"versions/missing/umf": 400}
        (mission,) = parse_mission_history([row], robot_id=self.robot.robot_id)
        version = MapVersion("floor", "revision")
        geometry = await self.client.map_geometry(self.robot, version)
        self.paths.clear()
        result = await self.client.mission_map(
            self.robot, mission, geometries={version: geometry}
        )
        self.assertEqual(
            self.paths, [b"/v1/downstairs/pmaps/floor/versions/missing/umf"]
        )
        first, second = present(result.revisions)
        self.assertIs(first.geometry, geometry)
        self.assertEqual(second.status_code, 400)
        joined = present(first.run)
        self.assertIs(joined.association, MissionMapAssociation.MATCHED)
        self.assertEqual(joined.floor, present(first.geometry).floor)
        self.assertEqual(joined.run, present(first.geometry).run_layers)
        self.assertEqual(joined.missed_areas, ())
        self.assertIsNone(second.run)
        self.assertIsNone(second.geometry)
        self.assertEqual(result.runs, (joined,))

    async def test_mission_map_request_only_id_does_not_read(self):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id_req": "request-only",
            "v4maps": ["v4-only"],
        }
        (mission,) = parse_mission_history([row], robot_id=self.other.robot_id)
        result = await self.client.mission_map(self.other, mission)
        self.assertIs(result.route, MissionMapRoute.NONE)
        self.assertIsNone(result.static_map_id)
        self.assertEqual(result.requested_static_map_id, "request-only")
        self.assertEqual(result.static_v4_map_ids, ("v4-only",))
        self.assertIsNone(result.revisions)
        self.assertIsNone(result.geometry)
        self.assertIsNone(result.rendered)
        self.assertIsNone(result.run)
        self.assertEqual(result.runs, ())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.rendered_requests, [])

    async def test_mission_map_missing_results_keep_status_codes(self):
        self.rendered_status = 400
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id": "missing-map",
        }
        (rendered_mission,) = parse_mission_history(
            [row], robot_id=self.other.robot_id
        )
        rendered = await self.client.mission_map(
            self.other, rendered_mission, width=64, height=64
        )
        self.assertIs(rendered.route, MissionMapRoute.STATIC_RENDERED)
        self.assertEqual(rendered.map_id, "missing-map")
        self.assertIsNone(rendered.rendered)
        self.assertEqual(rendered.status_code, 400)
        robot = self.other
        _ = await self.refresh_maps(robot, 4)
        v4_row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "v4maps": ["missing-v4"],
        }
        (v4_mission,) = parse_mission_history(
            [v4_row], robot_id=robot.robot_id
        )
        self.map_status = 400
        umf = await self.client.mission_map(robot, v4_mission)
        self.assertIs(umf.route, MissionMapRoute.STATIC_UMF)
        self.assertEqual(umf.map_id, "missing-v4")
        self.assertIsNone(umf.geometry)
        self.assertEqual(umf.status_code, 400)
        self.assertEqual(self.paths, [b"/v1/v4maps/missing-v4/umf"])
        self.assertEqual(len(self.rendered_requests), 1)

    async def test_floor_reports_belong_to_the_requested_revision(self):
        selected = self.body["maps"][0]
        selected["aggregate_floor_type"] = {
            "geometry": floor_geometry(
                {
                    "floor_type": "carpet",
                    "coordinates": [[[[0, 0], [1, 0], [1, 2], [0, 0]]]],
                }
            )
        }
        other = document()["maps"][0]
        other["map_header"]["version"] = "newer"
        other["layers"] = [floor_layer()]
        self.body["maps"].insert(0, other)
        floor = await self.client.map_geometry(
            self.robot, MapVersion("floor", "revision")
        )
        self.assertIsNone(floor.floor_types)
        (surface,) = present(floor.aggregate_floor_types)
        self.assertIs(surface.floor_type, FloorType.CARPET)
        self.assertEqual(surface.polygons[0].outlines[0][2], MapPoint(1, 2))
        self.assertEqual(len(self.paths), 1)

    async def test_segments_are_encoded_and_wrong_revision_is_a_service_error(
        self,
    ):
        with self.assertRaises(RoombaCloudServiceError):
            await self.client.map_geometry(
                self.robot, MapVersion("floor/a", "v ?#")
            )
        self.assertEqual(
            self.paths,
            [b"/v1/downstairs/pmaps/floor%2Fa/versions/v%20%3F%23/umf"],
        )
        for version in (
            MapVersion(".", "v"),
            MapVersion("map", ".."),
            MapVersion("map", ""),
        ):
            with self.assertRaises(ValueError):
                await self.client.map_geometry(self.robot, version)
        self.assertEqual(len(self.paths), 1)
