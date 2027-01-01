"""Constructed active timelines from the Classic MissionTimelineProvider contract."""

import unittest
from collections.abc import Iterable

from roombapy_cloud.commands import AreaType, CommandPayload
from roombapy_cloud.maps import MapVersion, parse_smart_maps
from roombapy_cloud.missions import (
    AreaPlan,
    MissionTimeline,
    PlanKind,
    PlannedArea,
    PlannedPolygon,
    PlanTarget,
    TimelineEventFields,
    parse_mission_history,
    parse_mission_timeline,
)
from tests.assertions import present
from tests.fixtures import MISSION

MAPS = parse_smart_maps(
    [
        {
            "pmap_id": "floor",
            "active_pmapv_id": "v",
            "user_pmapv_id": "edit",
            "active_pmapv_details": {
                "regions": [
                    {"id": "3", "name": "Kitchen"},
                    {"id": "4", "name": "Hall"},
                ],
                "zones": [{"id": "3", "name": "Table"}],
            },
        }
    ],
    robot_id="unit",
)
COMMAND: CommandPayload = {
    "command": "start",
    "pmap_id": "floor",
    "user_pmapv_id": "edit",
    "ordered": 0,
    "regions": [
        {"type": "rid", "region_id": "3"},
        {"type": "rid", "region_id": "4"},
    ],
}
ROOM: TimelineEventFields = {
    "type": "room",
    "ts": 11,
    "room": {"pmapId": "floor", "pmapvId": "v", "rid": "3"},
}
TRAVEL: TimelineEventFields = {
    "type": "travel",
    "ts": 11,
    "travel": {"pmapId": "floor", "pmapvId": "v", "dest": "room", "rid": "3"},
}
KITCHEN = PlannedArea(AreaType.ROOM, "3", "Kitchen")
HALL = PlannedArea(AreaType.ROOM, "4", "Hall")
TABLE = PlannedArea(AreaType.ZONE, "3", "Table")


def plan(
    *areas: PlanTarget, version: str = "v", ordered: int = 1
) -> TimelineEventFields:
    return {
        "type": "plan",
        "ts": 10,
        "plan": {
            "pmapId": "floor",
            "pmapvId": version,
            "type": "clean",
            "ordered": ordered,
            "upcoming": list(areas),
        },
    }


TARGETS: tuple[PlanTarget, ...] = (
    {"type": "rid", "rid": "3"},
    {"type": "zid", "zid": "3"},
    {"type": "rid", "rid": "3"},
)
PLAN = plan(*TARGETS)
FULL_PLAN = AreaPlan(
    "plan", "floor", "v", None, True, (KITCHEN, TABLE, KITCHEN)
)
AFTER_KITCHEN = AreaPlan("plan", "floor", "v", None, True, (TABLE, KITCHEN))
HALL_ONLY = AreaPlan("command", "floor", None, "edit", False, (HALL,))


def read(
    events: list[TimelineEventFields],
    finished: Iterable[TimelineEventFields] = (),
    *,
    robot_id: str = "unit",
    command: CommandPayload = COMMAND,
) -> MissionTimeline:
    return parse_mission_timeline(
        {
            "ver": "2.12.3",
            "nMssn": 42,
            "event": events,
            "finEvents": list(finished),
            "cmd": command,
        },
        robot_id=robot_id,
        smart_maps=MAPS,
    )


class TimelinePlans(unittest.TestCase):
    def test_finished_plans_preserve_targets_without_creating_visits(self):
        # Redacted j7 plan shapes, with a firmware polygon target added.
        directed: TimelineEventFields = {
            "type": "plan",
            "ts": 20,
            "plan": {
                "type": "drc",
                "ordered": 1,
                "pmapId": "floor",
                "pmapvId": "v",
                "upcoming": [
                    {"type": "rid", "rid": "3"},
                    {"type": "poly", "polyid": "3"},
                    {"type": "zid", "zid": "3"},
                ],
            },
        }
        all_rooms: TimelineEventFields = {
            "type": "plan",
            "ts": 10,
            "plan": {
                "type": "all",
                "ordered": 0,
                "pmapId": "floor",
                "upcoming": [],
            },
        }
        (job,) = parse_mission_history(
            [{**MISSION, "timeline": {"finEvents": [directed, all_rooms]}}],
            robot_id="unit",
            smart_maps=MAPS,
        )
        edited, initial = present(job.plan_events)
        self.assertIs(edited.kind, PlanKind.DIRECTED)
        self.assertTrue(edited.ordered)
        self.assertEqual(present(edited.recorded_at).timestamp(), 20)
        self.assertEqual(edited.targets, (KITCHEN, PlannedPolygon("3"), TABLE))
        self.assertIs(initial.kind, PlanKind.WHOLE_HOME)
        self.assertFalse(initial.ordered)
        self.assertIsNone(initial.map_version_id)
        self.assertEqual(initial.targets, ())
        self.assertEqual(job.visits, ())
        self.assertEqual(job.target_visits, ())

    def test_crossing_does_not_change_the_destination_or_remaining_plan(self):
        crossing: TimelineEventFields = {
            "type": "traversal",
            "ts": 12,
            "traversal": {
                "pmapId": "floor",
                "pmapvId": "v",
                "type": "region",
                "rid": "4",
            },
        }
        timeline = read([crossing, TRAVEL, PLAN])
        self.assertEqual(
            timeline.active_map_versions, {MapVersion("floor", "v")}
        )
        self.assertEqual(read([TRAVEL, PLAN]).active_map_versions, frozenset())
        if timeline.current_events is None:
            self.fail("Missing current events")
        current, travel, _ = timeline.current_events
        self.assertEqual(
            (current.kind, current.area_id, current.name),
            ("traversal", "4", "Hall"),
        )
        if travel.travel is None:
            self.fail("Missing travel destination")
        self.assertEqual(travel.travel.name, "Kitchen")
        self.assertEqual(timeline.area_plan, FULL_PLAN)
        self.assertEqual(timeline.room_visits, ())
        self.assertEqual(timeline.room_traversals, ())
        other = read([crossing], robot_id="other")
        if other.current_events is None:
            self.fail("Missing crossing on the other robot")
        self.assertIsNone(other.current_events[0].name)

    def test_plan_overrides_command_and_keeps_destination_until_arrival(self):
        moving = read([TRAVEL, PLAN])
        self.assertIsNone(moving.future_events)
        if moving.area_plan is None:
            self.fail("Missing plan while traveling")
        self.assertIs(moving.area_plan.ordered, True)
        self.assertEqual(moving.area_plan, FULL_PLAN)
        cleaning = read([ROOM, PLAN])
        self.assertEqual(cleaning.area_plan, AFTER_KITCHEN)
        if cleaning.command is None or cleaning.command.targets is None:
            self.fail("The original command lost its targets")
        self.assertEqual(cleaning.command.targets[1].area_id, "4")
        self.assertIn("Kitchen", repr(cleaning.area_plan))

    def test_unversioned_plan_leaves_the_edited_command_in_effect(
        self,
    ) -> None:
        unversioned: TimelineEventFields = {
            "type": "plan",
            "ts": 10,
            "plan": {
                "pmapId": "floor",
                "type": "drc",
                "ordered": 1,
                "upcoming": [{"type": "zid", "zid": "3"}],
            },
        }
        timeline = read([ROOM, unversioned])
        self.assertEqual(timeline.area_plan, HALL_ONLY)
        reported = present(present(timeline.current_events)[1].plan)
        self.assertIs(reported.kind, PlanKind.DIRECTED)
        self.assertEqual(reported.targets, (PlannedArea(AreaType.ZONE, "3"),))

    def test_latest_active_plan_precedes_finished_plan(self):
        older: TimelineEventFields = {
            **plan({"type": "rid", "rid": "4"}),
            "ts": 1,
            "ets": 9,
        }
        self.assertEqual(
            read([], [older]).area_plan,
            AreaPlan("plan", "floor", "v", None, True, (HALL,)),
        )
        self.assertEqual(read([PLAN], [older]).area_plan, FULL_PLAN)

    def test_command_requires_edited_version_and_tracks_progress(self):
        active = read([TRAVEL]).area_plan
        if active is None:
            self.fail("Missing plan from the original command")
        self.assertIs(active.ordered, False)
        self.assertEqual(
            active,
            AreaPlan("command", "floor", None, "edit", False, (KITCHEN, HALL)),
        )
        finished: TimelineEventFields = {**ROOM, "ets": 50}
        remaining = read([{"type": "pause", "ts": 50}], [finished])
        self.assertEqual(remaining.area_plan, HALL_ONLY)
        command = COMMAND.copy()
        del command["user_pmapv_id"]
        self.assertIsNone(read([ROOM], command=command).area_plan)

    def test_command_fallback_and_no_inferred_plan_after_finish(self):
        empty = plan()
        self.assertEqual(read([empty, ROOM]).area_plan, HALL_ONLY)
        self.assertIsNone(read([{"type": "fin", "ts": 30}], [empty]).area_plan)
        self.assertIsNone(
            read(
                [
                    {
                        "type": "zone",
                        "zone": {
                            "pmapId": "floor",
                            "pmapvId": "v",
                            "zid": "3",
                        },
                    }
                ]
            ).area_plan
        )

    def test_name_resolution_requires_same_robot_and_correct_version_kind(
        self,
    ):
        command: CommandPayload = {**COMMAND, "user_pmapv_id": "v"}
        wrong_revision = plan(*TARGETS, version="edit")
        for timeline in (
            read([], robot_id="other"),
            read([PLAN], robot_id="other"),
            read([], command=command),
            read([wrong_revision], command=command),
        ):
            if timeline.area_plan is None:
                self.fail("Unresolved names must preserve the plan")
            self.assertTrue(
                all(a.name is None for a in timeline.area_plan.areas)
            )

    def test_unmatched_area_falls_back_only_within_the_same_map(self):
        zone = plan({"type": "zid", "zid": "3"})
        self.assertEqual(read([ROOM, zone]).area_plan, HALL_ONLY)
        other: TimelineEventFields = {
            **ROOM,
            "room": {"pmapId": "another-floor", "pmapvId": "v", "rid": "3"},
        }
        self.assertIsNone(read([other, zone]).area_plan)

    def test_edited_plan_replaces_finished_targets_and_keeps_explicit_events(
        self,
    ):
        timeline = parse_mission_timeline(
            {
                "ver": "2.12.3",
                "nMssn": 42,
                "event": [PLAN],
                "finEvents": [{**ROOM, "ets": 12}],
                "futureEvents": [
                    {"type": "travel", "travel": {"dest": "dock"}}
                ],
            },
            robot_id="unit",
            smart_maps=MAPS,
        )
        self.assertEqual(timeline.area_plan, AFTER_KITCHEN)
        if (
            timeline.future_events is None
            or timeline.future_events[0].travel is None
        ):
            self.fail("Missing explicit trip to the dock")
        self.assertEqual(timeline.future_events[0].travel.destination, "dock")
        if timeline.visits is None:
            self.fail("Missing finished room visit")
        self.assertEqual(len(timeline.visits), 1)

    def test_invalid_plan_is_not_a_command_fallback(self):
        self.assertRaises(TypeError, read, [plan(*TARGETS, ordered=True)])
