"""Constructed current-job views from Classic state and timeline reports."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from roombapy_cloud import CurrentJob, JobTargetOptions
from roombapy_cloud.commands import AreaType, CommandPayload
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.missions import (
    CleaningTimeEstimate,
    IntervalKind,
    MissionTimeline,
    PlannedArea,
    TimelineEventFields,
    TimelineReport,
    parse_mission_timeline,
)
from roombapy_cloud.modes import OperatingMode
from roombapy_cloud.shadows import (
    CurrentState,
    MissionStatusFields,
    ReportedFields,
    parse_current_state,
)
from tests.assertions import present
from tests.fixtures import MISSION_STATUS

MAPS = parse_smart_maps(
    [
        {
            "pmap_id": "floor",
            "active_pmapv_id": "v",
            "user_pmapv_id": "edit",
            "active_pmapv_details": {
                "regions": [
                    {
                        "id": "3",
                        "name": "Kitchen",
                        "policies": {
                            "odoa_mode": 1,
                            "disabled_operating_modes": 4,
                            "override_operating_modes": 0,
                        },
                    },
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
    "ordered": 1,
    "params": {
        "operatingMode": 2,
        "twoPass": True,
        "noAutoPasses": False,
        "carpetBoost": False,
        "noKOZ": 0,
    },
    "regions": [
        {
            "type": "rid",
            "region_id": "3",
            "params": {"twoPass": False, "noAutoPasses": True},
        },
        {"type": "zid", "region_id": "3"},
    ],
}
ROOM: TimelineEventFields = {
    "type": "room",
    "ts": 900,
    "room": {"pmapId": "floor", "pmapvId": "v", "rid": "3"},
}
PAUSE: TimelineEventFields = {"type": "pause", "ts": 990}


def paused_state() -> CurrentState:
    status: MissionStatusFields = {
        **MISSION_STATUS,
        "cycle": "clean",
        "phase": "stop",
        "mssnStrtTm": 940,
        "nMssn": 8,
        "operatingMode": 2,
    }
    reported: ReportedFields = {
        "batPct": 80,
        "cleanMissionStatus": status,
    }
    return parse_current_state(
        {"timestamp": 1000, "state": {"reported": reported}},
        robot_id="unit",
    )


def charging_state(*, cycle: str = "clean") -> CurrentState:
    status: MissionStatusFields = {
        **MISSION_STATUS,
        "cycle": cycle,
        "phase": "charge",
        "mssnStrtTm": 900,
        "nMssn": 9,
        "rechrgTm": 1060,
    }
    reported: ReportedFields = {"cleanMissionStatus": status}
    return parse_current_state(
        {"timestamp": 1000, "state": {"reported": reported}},
        robot_id="unit",
    )


def read(report: TimelineReport) -> MissionTimeline:
    return parse_mission_timeline(report, robot_id="unit", smart_maps=MAPS)


class CurrentJobView(unittest.TestCase):
    def test_paused_job_combines_state_targets_options_and_estimate(
        self,
    ) -> None:
        timeline = replace(
            read(
                {
                    "ver": "2.12.3",
                    "nMssn": 8,
                    "cmd": COMMAND,
                    "event": [ROOM, PAUSE],
                    "finEvents": [],
                }
            ),
            time_estimate=CleaningTimeEstimate(
                total_minutes=13, active_area_minutes=8
            ),
        )
        paused = paused_state()
        job = CurrentJob(paused, timeline, timeline_supported=True)

        self.assertIs(job.state, paused)
        mission = present(job.mission)
        self.assertIs(mission, paused.mission)
        self.assertEqual(mission.phase, "stop")
        self.assertEqual(mission.elapsed_minutes, 1)
        self.assertIs(job.timeline_supported, True)
        self.assertEqual(job.estimated_minutes_remaining, 13)
        self.assertIsNone(job.recharge_ends_at)

        active = present(job.active_target)
        self.assertEqual(active.kind, AreaType.ROOM)
        self.assertEqual(active.area_id, "3")
        self.assertEqual(active.name, "Kitchen")
        self.assertEqual(
            active.area_policy, present(MAPS[0].room_policies).get("3")
        )
        self.assertEqual(
            job.remaining_targets,
            (
                PlannedArea(
                    AreaType.ZONE,
                    "3",
                    "Table",
                    area_policy=None,
                ),
            ),
        )

        options = present(job.options)
        params = present(options.parameters)
        self.assertEqual(params.operating_mode, OperatingMode.VACUUMING)
        self.assertIs(params.two_pass, True)
        self.assertIs(params.automatic_passes_disabled, False)
        self.assertIs(params.carpet_boost, False)
        self.assertIs(params.ignore_keep_out_zones, False)
        self.assertEqual(len(options.targets), 2)
        self.assertEqual(
            (options.targets[0].kind, options.targets[0].area_id),
            (AreaType.ROOM, "3"),
        )
        target_params = present(options.targets[0].parameters)
        self.assertIs(target_params.two_pass, False)
        self.assertIs(target_params.automatic_passes_disabled, True)
        self.assertIsNone(options.targets[1].parameters)

        interruption = present(job.interruption)
        self.assertEqual(interruption.kind, IntervalKind.PAUSE)
        self.assertEqual(
            interruption.started_at, datetime.fromtimestamp(990, UTC)
        )
        self.assertIs(job.command, timeline.command)

    def test_travel_target_and_charge_deadline(self) -> None:
        timeline = read(
            {
                "ver": "2.12.3",
                "nMssn": 9,
                "cmd": {
                    "command": "start",
                    "pmap_id": "floor",
                    "user_pmapv_id": "edit",
                    "ordered": 0,
                    "regions": [{"type": "zid", "region_id": "3"}],
                },
                "event": [
                    {"type": "charge", "ts": 950},
                    {
                        "type": "travel",
                        "ts": 910,
                        "travel": {
                            "pmapId": "floor",
                            "pmapvId": "v",
                            "dest": "zone",
                            "zid": "3",
                        },
                    },
                ],
                "finEvents": [],
            }
        )
        charging = charging_state()
        job = CurrentJob(charging, timeline, timeline_supported=True)

        active = present(job.active_target)
        self.assertEqual(active.kind, AreaType.ZONE)
        self.assertEqual(active.name, "Table")
        self.assertEqual(
            job.remaining_targets,
            (PlannedArea(AreaType.ZONE, "3", "Table", area_policy=None),),
        )
        self.assertEqual(
            job.recharge_ends_at, datetime.fromtimestamp(1060, UTC)
        )
        self.assertEqual(job.minutes_until_recharged, 1)
        interruption = present(job.interruption)
        self.assertEqual(interruption.kind, IntervalKind.CHARGING)
        self.assertEqual(
            interruption.started_at, datetime.fromtimestamp(950, UTC)
        )
        options = present(job.options)
        self.assertIsNone(options.parameters)
        self.assertEqual(
            options.targets,
            (JobTargetOptions(AreaType.ZONE, "3", None),),
        )

    def test_state_only_job_keeps_recharge_and_leaves_timeline_fields_unknown(
        self,
    ) -> None:
        charging = charging_state()
        job = CurrentJob(charging, timeline_supported=None)
        self.assertIsNone(job.timeline_supported)
        self.assertIsNone(job.timeline)
        self.assertIs(job.mission, charging.mission)
        self.assertEqual(
            job.recharge_ends_at, datetime.fromtimestamp(1060, UTC)
        )
        self.assertEqual(job.minutes_until_recharged, 1)
        self.assertIsNone(job.command)
        self.assertIsNone(job.options)
        self.assertIsNone(job.active_target)
        self.assertIsNone(job.remaining_targets)
        self.assertIsNone(job.interruption)
        self.assertIsNone(job.estimated_minutes_remaining)

    def test_finished_timeline_has_no_active_target_or_options(self) -> None:
        timeline = read(
            {
                "ver": "2.12.3",
                "nMssn": 9,
                "event": [{"type": "fin", "ts": 1000}],
                "finEvents": [],
            }
        )
        idle = charging_state(cycle="none")
        job = CurrentJob(idle, timeline, timeline_supported=True)
        self.assertIsNotNone(job.timeline)
        self.assertIsNone(job.active_target)
        self.assertIsNone(job.remaining_targets)
        self.assertIsNone(job.interruption)
        self.assertIsNone(job.command)
        self.assertIsNone(job.options)
        self.assertIsNone(job.estimated_minutes_remaining)
