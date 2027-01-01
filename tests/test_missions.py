"""Constructed Classic history cases for portable offline use."""

import unittest
from datetime import UTC, datetime, timedelta

from roombapy_cloud import (
    CleaningPasses,
    CommandEventType,
    CommandName,
    MapVersion,
    MatchBasis,
    MissionInitiator,
    MissionOutcome,
    MissionStatus,
    ObstacleSensitivity,
    PassOverlap,
    VisitStatus,
    WifiHistogram,
    match_mission_history,
)
from roombapy_cloud.commands import AreaType, CommandPayload, CommandPolygon
from roombapy_cloud.docks import DockState, parse_dock_history
from roombapy_cloud.faults import FaultKind, FaultReason, MissionFault
from roombapy_cloud.maps import AreaObstacleAvoidance, parse_smart_maps
from roombapy_cloud.missions import (
    AreaCoverage,
    DockReturnReason,
    FinishedEventFields,
    HistoryRecord,
    IntervalKind,
    LayerChanges,
    LocalizationDetails,
    MapVersionFields,
    MissionFlag,
    MissionMapChanges,
    MissionMapFields,
    MopService,
    PlanFields,
    PolygonFields,
    PolygonTarget,
    TimelineErrorType,
    TimelineEventFields,
    TimelineMarker,
    TimelineReport,
    TravelDestination,
    TravelDetails,
    TravelFields,
    TravelStatus,
    TraversalFields,
    VisitCode,
    VisitFields,
    WaypointFields,
    WaypointTarget,
    join_mission_details,
    parse_mission_history,
    parse_mission_timeline,
)
from roombapy_cloud.pads import PadCategory
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.shadows import MissionStatusFields, parse_current_state
from tests.assertions import present
from tests.fixtures import MISSION, MISSION_108, MISSION_STATUS

TIMELINE: TimelineReport = {"ver": "2.12.3", "nMssn": 1}


class MissionHistory(unittest.TestCase):
    def test_wifi_percentages_and_zero_sample_history(self) -> None:
        # Classic simulator base 219, a zero-sample Sapphire report and
        # an older history row without a Wi-Fi report.
        sampled, empty, missing = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 219,
                    "durationM": 164,
                    "wlBars": [7, 39, 50, 4, 0],
                    "startEndWlBars": [3, 0],
                    "wifiChannel": 11,
                },
                {**MISSION, "wlBars": [0, 0, 0, 0, 0]},
                MISSION,
            ]
        )
        self.assertEqual(sampled.wifi_channel, 11)
        self.assertEqual(sampled.wifi_start_bars, 3)
        self.assertEqual(sampled.wifi_end_bars, 0)
        bars = present(sampled.wifi_histogram)
        self.assertEqual(bars.three_bars, 39)
        self.assertEqual(bars.two_bars, 50)
        self.assertEqual(bars.zero_bars, 0)
        self.assertEqual(bars.median_bars, 2)
        self.assertEqual(bars.dominant_percent, 50)
        no_samples = present(empty.wifi_histogram)
        self.assertEqual(no_samples, (0, 0, 0, 0, 0))
        self.assertIsNone(no_samples.dominant_percent)
        self.assertIsNone(no_samples.median_bars)
        self.assertIsNone(no_samples.standard_deviation_bars)
        self.assertIsNone(empty.wifi_start_bars)
        self.assertIsNone(empty.wifi_end_bars)
        self.assertIsNone(empty.wifi_channel)
        self.assertIsNone(missing.wifi_histogram)

    def test_wifi_split_evenly_between_two_levels(self) -> None:
        bars = WifiHistogram(50, 0, 0, 50, 0)
        self.assertEqual(bars.median_bars, 2.5)
        self.assertEqual(bars.standard_deviation_bars, 1.5)
        self.assertEqual(bars.dominant_percent, 50)

    def test_unknown_command_and_event_keep_their_reported_names(self) -> None:
        # Constructed forward-compatible command on a Classic history row.
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "cmd": {"command": "futureAction", "event": "futureEvent"},
                }
            ]
        )
        command = present(job.command)
        self.assertIs(command.name, CommandName.UNKNOWN)
        self.assertEqual(command.raw_name, "futureAction")
        self.assertIs(command.event, CommandEventType.UNKNOWN)
        self.assertEqual(command.raw_event, "futureEvent")

    def test_named_mission_initiator_in_history_and_timeline(self) -> None:
        for source, expected in (
            ("manual", MissionInitiator.MANUAL),
            ("localApp", MissionInitiator.LOCAL_APP),
            ("rmtApp", MissionInitiator.REMOTE_APP),
            ("iftttc", MissionInitiator.AUTOMATION),
            ("team", MissionInitiator.TEAMING),
            ("unrecognized", MissionInitiator.UNKNOWN),
        ):
            command: CommandPayload = {"command": "start", "initiator": source}
            (mission,) = parse_mission_history(
                [{**MISSION, "initiator": source, "cmd": command}]
            )
            timeline = parse_mission_timeline(
                {**TIMELINE, "cmd": command}, robot_id="unit"
            )
            self.assertIs(mission.initiator, expected)
            self.assertEqual(mission.raw_initiator, source)
            self.assertEqual(present(timeline.command).raw_initiator, source)
            self.assertIs(present(mission.command).initiator, expected)
            self.assertIs(present(timeline.command).initiator, expected)
        self.assertEqual(MissionInitiator.REMOTE_APP.value, "remote_app")
        missing = parse_mission_timeline(
            {**TIMELINE, "cmd": {"command": "start"}}, robot_id="unit"
        )
        self.assertIsNone(present(missing.command).initiator)

    def test_integer_switches_decode_only_supported_codes(self):
        for code, expected in ((0, False), (1, True), (2, None)):
            command: CommandPayload = {
                "command": "start",
                "params": {
                    "noKOZ": code,
                    "swScrub": code,
                    "learnOneMore": code,
                    "padWashAfter": code,
                },
            }
            (mission,) = parse_mission_history([{**MISSION, "cmd": command}])
            switches = present(present(mission.command).parameters)
            self.assertIs(switches.ignore_keep_out_zones, expected)
            self.assertIs(switches.scrub, expected)
            self.assertIs(switches.additional_mapping, expected)
            self.assertIs(switches.wash_pad_after_region, expected)
            self.assertIs(switches.has_unknown_options, expected is None)

    def test_history_preserves_zero_and_unknown(self):
        (mission,) = parse_mission_history(
            [{**MISSION, "nMssn": 0, "startTime": 0, "runM": 0, "chrgs": None}]
        )
        self.assertEqual(mission.cleaning_minutes, 0)
        self.assertIsNone(mission.recharges)

    def test_obstacle_sensitivities_are_preserved(self):
        # Constructed from the Classic history sensitivity mapping.
        values = {"robot_dock": 2, "cables": 0}
        report: HistoryRecord = {**MISSION, "odoaFeats": values}
        (mission,) = parse_mission_history([report])
        values["robot_dock"] = 0
        self.assertEqual(
            mission.obstacle_sensitivities,
            {
                "robot_dock": ObstacleSensitivity.MID,
                "cables": ObstacleSensitivity.OFF,
            },
        )
        report["odoaFeats"] = {}
        self.assertEqual(
            parse_mission_history([report])[0].obstacle_sensitivities, {}
        )
        del report["odoaFeats"]
        self.assertIsNone(
            parse_mission_history([report])[0].obstacle_sensitivities
        )

    def test_obstacle_sensitivity_firmware_enum(self):
        # All four values from the Ruby PbODOASensitivity descriptor.
        for code, sensitivity in enumerate(
            (
                ObstacleSensitivity.OFF,
                ObstacleSensitivity.HIGH,
                ObstacleSensitivity.MID,
                ObstacleSensitivity.LOW,
            )
        ):
            with self.subTest(code=code):
                (mission,) = parse_mission_history(
                    [{**MISSION, "odoaFeats": {"robot_dock": code}}]
                )
                self.assertIs(
                    present(mission.obstacle_sensitivities)["robot_dock"],
                    sensitivity,
                )

    def test_android_completion_status_map(self):
        # Android 7.18.0 MissionHistoryItem.mCompletionStatusMap.
        for code, name in (
            ("ok", "COMPLETED"),
            ("full", "FULL"),
            ("stuck", "STUCK"),
            ("cncl", "CANCELLED"),
            ("bat", "LOW_BATTERY"),
            ("schErr", "CLOCK_ERROR"),
            ("busy", "BUSY"),
            ("none", "NONE"),
            ("inc", "INCOMPLETE"),
            ("empty", "EMPTY"),
        ):
            with self.subTest(code=code):
                (run,) = parse_mission_history(
                    [{**MISSION, "nMssn": 1, "startTime": 0, "done": code}]
                )
                self.assertIs(run.outcome, MissionOutcome[name])

    def test_reported_fault_is_independent_of_outcome_and_rescues(self):
        for done, expected in (
            ("ok", MissionOutcome.COMPLETED),
            ("cncl", MissionOutcome.CANCELLED),
            ("stuck", MissionOutcome.STUCK),
        ):
            with self.subTest(done=done):
                (job,) = parse_mission_history(
                    [
                        {
                            **MISSION,
                            "nMssn": 1,
                            "startTime": 0,
                            "done": done,
                            "pauseId": 12,
                            "saves": 1,
                        }
                    ]
                )
                self.assertIs(job.outcome, expected)
                self.assertEqual(job.rescues, 1)
                fault = present(job.fault)
                self.assertIs(fault.kind, FaultKind.STUCK)
                self.assertIs(fault.reason, FaultReason.CLIFF_SENSOR)

    def test_pause_id_distinguishes_robot_charging_start_and_dock_errors(self):
        for code, kind, number, reason in (
            (16, FaultKind.STUCK, 16, FaultReason.ROBOT_MOVED),
            (
                104,
                FaultKind.CHARGING,
                4,
                FaultReason.CHARGING_CONTACTS_NEED_CLEANING,
            ),
            (216, FaultKind.START_REFUSAL, 16, ReadinessReason.BIN_FULL),
            (231, FaultKind.START_REFUSAL, 31, ReadinessReason.TANK_LOW),
            (
                270,
                FaultKind.START_REFUSAL,
                70,
                FaultReason.SCHEDULE_CONFLICT_WITH_DO_NOT_DISTURB,
            ),
            (299, FaultKind.START_REFUSAL, 99, ReadinessReason.UNKNOWN),
            (351, FaultKind.DOCK, 351, DockState.CLOGGED),
            (1000, FaultKind.STUCK, 1000, FaultReason.LEFT_SIDE_BRUSH_STALLED),
            (8986, FaultKind.MESSAGE, 1, FaultReason.LOW_BATTERY_OFF_DOCK),
        ):
            with self.subTest(code=code):
                (job,) = parse_mission_history(
                    [{**MISSION, "nMssn": 1, "startTime": 0, "pauseId": code}]
                )
                self.assertEqual(job.error_code, code)
                self.assertEqual(job.fault, MissionFault(kind, number, reason))

    def test_unclassified_pause_does_not_invent_a_fault(self):
        for code in (None, 0, -1, 271, 9876):
            with self.subTest(code=code):
                (job,) = parse_mission_history(
                    [
                        {
                            **MISSION,
                            "nMssn": 1,
                            "startTime": 0,
                            "done": "stuck",
                            "pauseId": code,
                        }
                    ],
                    robot_id="unit",
                )
                self.assertEqual(job.error_code, code)
                self.assertIsNone(job.fault)
                self.assertIs(job.outcome, MissionOutcome.STUCK)
                detail = join_mission_details(
                    job, dock_history=parse_dock_history({"EvacReports": []})
                )
                self.assertEqual(detail.evacuation_reports, ())
                self.assertEqual(detail.error_code, code)
                self.assertIsNone(detail.fault)

    def test_android_duration_and_history_fields(self) -> None:
        # MissionHistoryItem.getDuration and MissionBottomSheetViewModel.
        run, partial = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "runM": 30,
                    "pauseM": 5,
                    "chrgM": 10,
                    "doneM": 2,
                    "durationM": 47,
                    "pauseId": 12,
                    "saves": 1,
                },
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": 0,
                    "runM": 30,
                    "durationM": 35,
                },
            ]
        )
        self.assertEqual(run.duration_minutes, 45)
        self.assertEqual(run.reported_duration_minutes, 47)
        self.assertEqual(run.done_minutes, 2)
        self.assertEqual(run.error_code, 12)
        self.assertEqual(run.rescues, 1)
        self.assertEqual(partial.duration_minutes, 30)
        self.assertEqual(partial.reported_duration_minutes, 35)
        self.assertIsNone(partial.rescues)

    def test_paused_run_and_missing_measurements(self):
        run, sparse = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": 1577836800,
                    "runM": 0,
                    "durationM": 90,
                    "dirt": 0,
                    "sqft": 0,
                    "chrgs": 0,
                    "evacs": 0,
                    "pauseM": 90,
                    "chrgM": 0,
                    "done": "cncl",
                    "done_raw": "usrEnd",
                    "pmaps_info": [],
                },
                {**MISSION, "nMssn": 1, "startTime": 1577750400},
            ]
        )
        self.assertEqual((run.number, sparse.number), (2, 1))
        self.assertEqual(run.started_at, datetime(2020, 1, 1, tzinfo=UTC))
        self.assertEqual((run.cleaning_minutes, run.duration_minutes), (0, 90))
        self.assertEqual(
            (run.dirt_events, run.area_sqft, run.recharges, run.evacuations),
            (0, 0, 0, 0),
        )
        self.assertIs(run.outcome, MissionOutcome.CANCELLED)
        self.assertEqual((run.paused_minutes, run.charging_minutes), (90, 0))
        self.assertIsNone(sparse.paused_minutes)
        self.assertIsNone(sparse.charging_minutes)
        self.assertIsNone(sparse.room_visits)
        self.assertIsNone(sparse.intervals)
        self.assertEqual(run.raw_outcome, "usrEnd")
        self.assertEqual(run.maps, ())
        self.assertIsNone(sparse.maps)
        self.assertIsNone(sparse.dirt_events)

    def test_active_mission_match_is_robot_scoped_and_preserves_ambiguity(
        self,
    ):
        # Constructed from the Classic status identifiers and report shape.
        records: list[HistoryRecord] = [
            {
                **MISSION,
                "nMssn": 7,
                "startTime": 100,
                "missionId": "current",
                "done": "ok",
            },
            {
                **MISSION,
                "nMssn": 7,
                "startTime": 90,
                "missionId": "previous",
                "done": "stuck",
            },
            {
                **MISSION,
                "nMssn": 7,
                "startTime": 100,
                "missionId": "current",
                "done": "ok",
            },
        ]
        history = parse_mission_history(records, robot_id="vacuum")
        other = parse_mission_history(records[:1], robot_id="mop")

        def read(fields: MissionStatusFields) -> MissionStatus:
            state = parse_current_state(
                {
                    "timestamp": 160,
                    "state": {"reported": {"cleanMissionStatus": fields}},
                }
            )
            return present(state.mission)

        status = read(
            {
                **MISSION_STATUS,
                "nMssn": 7,
                "missionId": "current",
                "mssnStrtTm": 100,
            }
        )
        match = match_mission_history(
            status, (*history, *other), robot_id="vacuum"
        )
        self.assertTrue(match.published)
        self.assertTrue(match.ambiguous)
        self.assertIsNone(match.mission)
        self.assertEqual(match.matches, (history[0], history[2]))
        pending = read(
            {**MISSION_STATUS, "nMssn": 8, "missionId": "unpublished"}
        )
        missing = match_mission_history(pending, history, robot_id="vacuum")
        self.assertEqual(missing.matches, ())
        self.assertIs(present(missing.reference).basis, MatchBasis.MISSION_ID)
        published = match_mission_history(
            status, [], robot_id="vacuum"
        ).reconcile(history)
        self.assertIs(published.mission, history[0])
        self.assertEqual(published.reconcile((*other, *history)), published)
        self.assertEqual(published.reconcile([]), published)
        (updated,) = parse_mission_history(
            [{**records[0], "sqft": 123}], robot_id="vacuum"
        )
        changed = published.reconcile([updated])
        self.assertTrue(changed.ambiguous)
        self.assertEqual(changed.matches, (history[0], updated))
        running: MissionStatusFields = {
            **MISSION_STATUS,
            "cycle": "clean",
            "phase": "run",
            "nMssn": 7,
            "mssnM": 1,
        }
        without_uid = read({**running, "mssnStrtTm": 100})
        timed = match_mission_history(without_uid, history, robot_id="vacuum")
        self.assertEqual(timed.matches, (history[0], history[2]))
        self.assertIs(
            present(timed.reference).basis, MatchBasis.NUMBER_AND_START
        )
        number_only = read(running)
        matched = match_mission_history(
            number_only, history, robot_id="vacuum"
        )
        self.assertEqual(matched.matches, tuple(history))
        self.assertIs(present(matched.reference).basis, MatchBasis.NUMBER_ONLY)
        self.assertTrue(matched.reconcile(history).ambiguous)
        self.assertIsNone(matched.mission)

    def test_interrupted_timeline_matches_after_an_earlier_command(
        self,
    ) -> None:
        # Lewis simulator mission 103, with the software identifier redacted.
        command: CommandPayload = {
            "command": "clean",
            "initiator": "manual",
            "time": 1613057877,
        }
        timeline = parse_mission_timeline(
            {
                "ver": "2.1.0",
                "nMssn": 103,
                "cmd": command,
                "event": [{"type": "fin", "ts": 1613065017}],
            },
            robot_id="vacuum",
        )
        history = parse_mission_history(
            [
                {
                    "nMssn": 103,
                    "softwareVer": "lewis+fixture",
                    "timestamp": 1613065039,
                    "startTime": 1613057952,
                    "initiator": "manual",
                    "cmd": command,
                    "dockedAtStart": True,
                    "done": "bat",
                    "done_raw": "bat",
                    "flags": 32,
                    "pauseId": 46,
                    "durationM": 118,
                    "runM": 74,
                    "pauseM": 44,
                    "chrgM": 0,
                    "doneM": 0,
                }
            ],
            robot_id="vacuum",
        )
        run = present(timeline.match_history(history).mission)
        self.assertIs(run.outcome, MissionOutcome.LOW_BATTERY)
        self.assertEqual(run.cleaning_minutes, 74)
        requested = present(present(timeline.command).timestamp)
        self.assertEqual(
            present(run.started_at) - requested, timedelta(seconds=75)
        )

    def test_timeline_matching_keeps_repeated_numbers_scoped(self) -> None:
        # Two runs after a counter reset and a second robot on the account.
        records: list[HistoryRecord] = [
            {**MISSION, "nMssn": 7, "missionId": "latest"},
            {**MISSION, "nMssn": 7, "missionId": "earlier"},
        ]
        latest, earlier = parse_mission_history(records, robot_id="vacuum")
        (other,) = parse_mission_history(records[:1], robot_id="mop")
        timeline = parse_mission_timeline(
            {"ver": "2.5.0", "nMssn": 7, "mission_id": "latest"},
            robot_id="vacuum",
        )
        self.assertFalse(timeline.match_history([earlier, other]).published)
        history = [earlier, other, latest]
        self.assertIs(timeline.match_history(iter(history)).mission, latest)
        legacy = parse_mission_timeline(
            {"ver": "2.2.0", "nMssn": 7}, robot_id="vacuum"
        )
        match = legacy.match_history(history)
        self.assertEqual(match.matches, (earlier, latest))
        self.assertTrue(match.ambiguous)
        self.assertIsNone(match.mission)

    def test_tidy_link_matches_only_the_source_uid_on_the_same_robot(self):
        # Constructed from Classic's tidy command builder and Ruby's command schema.
        outline: list[list[float]] = [[0, 0], [2, 1.5], [-3, 0], [0, 0]]
        command: CommandPayload = {
            "command": "tidy",
            "pmap_id": "floor",
            "linked_mssn_id": "source-uid",
            "id_multipolys": [
                {"id": "target", "poly": [outline]},
                {"id": "other", "poly": [outline]},
            ],
        }
        source: HistoryRecord = {
            **MISSION,
            "nMssn": 5,
            "startTime": 10,
            "missionId": "source-uid",
        }
        follow_up: HistoryRecord = {
            **MISSION,
            "nMssn": 7,
            "startTime": 40,
            "missionId": "new-uid",
            "linked_mssn_id": "source-uid",
            "cmd": command,
        }
        tidy, unrelated, first, second = parse_mission_history(
            [
                follow_up,
                {**source, "missionId": "different", "startTime": 20},
                source,
                source,
            ],
            robot_id="vacuum",
        )
        (other_robot,) = parse_mission_history([source], robot_id="mop")
        self.assertEqual(tidy.linked_mission_id, "source-uid")
        self.assertEqual(
            tidy.linked_missions(
                iter([first, unrelated, other_robot, second])
            ),
            (first, second),
        )
        parsed = present(tidy.command)
        self.assertEqual(parsed.linked_mission_id, "source-uid")
        self.assertEqual(parsed.map_id, "floor")
        expected_outline = (((0, 0), (2, 1.5), (-3, 0), (0, 0)),)
        self.assertEqual(
            parsed.polygons,
            (
                CommandPolygon("target", expected_outline),
                CommandPolygon("other", expected_outline),
            ),
        )
        self.assertIsNone(parsed.targets)
        self.assertIsNone(tidy.target_visits)
        self.assertIn("source-uid", repr(tidy))
        self.assertIn("1.5", repr(tidy))
        unscoped, original = parse_mission_history([follow_up, source])
        self.assertEqual(unscoped.linked_missions([original]), ())

    def test_additional_learning_in_history_and_timeline(self):
        for value, expected in ((1, True), (0, False)):
            command: CommandPayload = {
                "command": "train",
                "params": {"learnOneMore": value},
            }
            row: HistoryRecord = {
                **MISSION,
                "nMssn": 1,
                "startTime": 0,
                "cmd": command,
            }
            (job,) = parse_mission_history([row])
            live = parse_mission_timeline(
                {**TIMELINE, "cmd": command}, robot_id="vacuum"
            )
            self.assertEqual(job.command, live.command)
            parsed = present(job.command)
            self.assertIs(
                present(parsed.parameters).additional_mapping, expected
            )

    def test_command_link_does_not_fabricate_a_history_link_or_a_visit(self):
        command: CommandPayload = {
            "command": "tidy",
            "linked_mssn_id": "source",
            "id_multipolys": [],
        }
        (job,) = parse_mission_history(
            [{**MISSION, "nMssn": 1, "startTime": 0, "cmd": command}]
        )
        live = parse_mission_timeline(
            {**TIMELINE, "cmd": command}, robot_id="vacuum"
        )
        self.assertIsNone(job.linked_mission_id)
        self.assertEqual(job.command, live.command)
        self.assertEqual(present(live.command).polygons, ())
        self.assertIsNone(live.area_plan)

    def test_command_polygon_rejects_nonnumeric_coordinate(self):
        command: CommandPayload = {
            "command": "tidy",
            "id_multipolys": [{"id": "p", "poly": [[[1, False]]]}],
        }
        self.assertRaisesRegex(
            TypeError,
            "polygon coordinates",
            parse_mission_timeline,
            {**TIMELINE, "cmd": command},
            robot_id="vacuum",
        )

    def test_history_pass_overlap_uses_classic_presets(self) -> None:
        # Classic718 MoppingAssetConstants and San Marino's unset reading.
        for value, expected in (
            (25, PassOverlap.EXTENDED_CLEAN),
            (67, PassOverlap.DETAIL_CLEAN),
            (85, PassOverlap.DEEP_CLEAN),
            (4294967295, None),
        ):
            with self.subTest(value=value):
                (job,) = parse_mission_history(
                    [{**MISSION, "rankOverlap": value}]
                )
                self.assertIs(job.pass_overlap, expected)
        (missing,) = parse_mission_history([MISSION])
        self.assertIsNone(missing.pass_overlap)

    def test_static_map_and_requested_id_are_independent(self):
        # Constructed legacy map references from the Android history reader.
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id_req": "private-request",
        }
        requested, stored, empty, persistent = parse_mission_history(
            [
                row,
                {**row, "map_id": "private-map"},
                {**row, "map_id": "", "pmaps_robot": [{"other": "v"}]},
                {**row, "pmaps": [{"floor": "v"}]},
            ]
        )
        self.assertFalse(requested.has_associated_map)
        self.assertIsNone(requested.static_map_id)
        self.assertTrue(stored.has_associated_map)
        self.assertEqual(stored.static_map_id, "private-map")
        self.assertEqual(stored.requested_static_map_id, "private-request")
        self.assertIn("private", repr(stored))
        self.assertFalse(empty.has_associated_map)
        self.assertTrue(persistent.has_associated_map)

    def test_static_v4_map_ids_preserve_every_id_and_robot_inventory(self):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "map_id_req": "private-request",
            "v4maps": ["first-v4", "selected-v4", "selected-v4"],
            "v4maps_robot": ["robot-v4"],
        }
        (job, absent, empty) = parse_mission_history(
            [
                row,
                {**MISSION, "nMssn": 2, "startTime": 0},
                {**MISSION, "nMssn": 3, "startTime": 0, "v4maps": []},
            ]
        )
        self.assertEqual(
            job.static_v4_map_ids,
            ("first-v4", "selected-v4", "selected-v4"),
        )
        self.assertEqual(job.robot_static_v4_map_ids, ("robot-v4",))
        self.assertEqual(job.static_v4_map_id, "selected-v4")
        self.assertTrue(job.has_associated_map)
        self.assertIn("private", repr(job))
        self.assertIn("v4", repr(job))
        self.assertIsNone(absent.static_v4_map_ids)
        self.assertIsNone(absent.static_v4_map_id)
        self.assertFalse(absent.has_associated_map)
        self.assertEqual(empty.static_v4_map_ids, ())
        self.assertIsNone(empty.static_v4_map_id)
        self.assertFalse(empty.has_associated_map)

    def test_map_versions_stay_paired(self):
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 1577836800,
                    "pmaps_info": [
                        {"pmap_id": "a", "pmapv_id": "2"},
                        {"pmap_id": "b", "pmapv_id": "1"},
                    ],
                }
            ]
        )
        self.assertEqual(
            run.maps, (MapVersion("a", "2"), MapVersion("b", "1"))
        )

    def test_persistent_map_lists_keep_repeated_revisions_and_robot_only_maps(
        self,
    ):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "pmaps": [{"floor": "1"}, {"floor": "2"}, {"floor": "2"}],
            "pmaps_robot": {"floor": "2", "upstairs": "3"},
            "pmaps_info": [{"pmap_id": "floor", "pmapv_id": "1"}],
        }
        (job,) = parse_mission_history([row])
        self.assertEqual(
            job.maps,
            (
                MapVersion("floor", "1"),
                MapVersion("floor", "2"),
                MapVersion("floor", "2"),
            ),
        )
        self.assertEqual(
            job.robot_maps,
            (MapVersion("floor", "2"), MapVersion("upstairs", "3")),
        )
        self.assertIsNone(job.map_changes)

    def test_empty_service_maps_do_not_inherit_robot_maps_or_change_metadata(
        self,
    ):
        row: HistoryRecord = {
            **MISSION,
            "nMssn": 1,
            "startTime": 0,
            "pmaps": [],
            "pmaps_robot": [{"a": "robot"}],
            "pmaps_info": [
                {
                    "pmap_id": "a",
                    "pmapv_id": "detail",
                    "umf_layer_deltas": {
                        "changelog": {"adds": {}, "changes": {}, "deletes": {}}
                    },
                }
            ],
        }
        (job,) = parse_mission_history([row])
        self.assertEqual(job.maps, ())
        self.assertEqual(job.robot_maps, (MapVersion("a", "robot"),))
        self.assertEqual(
            present(job.map_changes)[0].version, MapVersion("a", "detail")
        )

    def test_map_changes_are_scoped_to_each_reported_revision(self):
        def entry(
            version: str,
            adds: LayerChanges,
            changes: LayerChanges,
            deletes: LayerChanges,
        ) -> MissionMapFields:
            return {
                "pmap_id": "floor",
                "pmapv_id": version,
                "umf_layer_deltas": {
                    "changelog": {
                        "adds": adds,
                        "changes": changes,
                        "deletes": deletes,
                    }
                },
            }

        rows: list[MissionMapFields] = [
            entry("1", {"regions": [{"id": "3"}]}, {}, {}),
            entry("2", {}, {"map_header": {"robot_orientation_rad": 0}}, {}),
            entry(
                "3",
                {"regions": []},
                {"map_header": {"robot_orientation_rad": False}},
                {"regions": [{"id": "3"}]},
            ),
            {"pmap_id": "other", "pmapv_id": "1"},
        ]
        (job,) = parse_mission_history(
            [{**MISSION, "nMssn": 1, "startTime": 0, "pmaps_info": rows}]
        )
        self.assertEqual(present(job.maps)[-1], MapVersion("other", "1"))
        self.assertEqual(
            job.map_changes,
            (
                MissionMapChanges(MapVersion("floor", "1"), True, None),
                MissionMapChanges(MapVersion("floor", "2"), False, 0),
                MissionMapChanges(MapVersion("floor", "3"), False, None),
            ),
        )
        _, second, third = present(job.map_changes)
        self.assertTrue(second.rotated)
        self.assertFalse(third.rotated)

    def test_incomplete_changelog_keeps_the_map_but_changes_are_unknown(self):
        info: MissionMapFields = {
            "pmap_id": "a",
            "pmapv_id": "v",
            "umf_layer_deltas": {"changelog": {"adds": {}, "changes": {}}},
        }
        (job,) = parse_mission_history(
            [{**MISSION, "nMssn": 1, "startTime": 0, "pmaps_info": [info]}]
        )
        self.assertEqual(job.maps, (MapVersion("a", "v"),))
        self.assertIsNone(job.map_changes)

    def test_coverage_keeps_zero_and_partial_measurements_on_each_visit(self):
        room: VisitFields = {"pmapId": "floor", "pmapvId": "v", "rid": "3"}
        events: list[TimelineEventFields] = [
            {"type": "room", "ts": 0, "ets": 10, "room": room},
            {
                "type": "room",
                "ts": 10,
                "ets": 20,
                "room": {**room, "area": 0, "passArea": 0},
            },
            {
                "type": "room",
                "ts": 20,
                "ets": 30,
                "room": {
                    **room,
                    "passCount": 2,
                    "passArea": 5,
                    "totalArea": 7,
                },
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "startTime": 0,
                    "nMssn": 1,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        timeline = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": events,
                "event": [
                    {
                        "type": "room",
                        "ts": 30,
                        "room": {**room, "area": 12, "passArea": 4},
                    }
                ],
            },
            robot_id="unit",
        )
        for report in (job, timeline):
            missing, empty, second = present(report.room_visits)
            self.assertIsNone(missing.coverage)
            self.assertEqual(empty.coverage, AreaCoverage(0, 0, None))
            self.assertEqual(second.coverage, AreaCoverage(None, 5, 7))
        self.assertIsNone(job.area_sqft)
        self.assertEqual(
            present(timeline.current_events)[0].coverage,
            AreaCoverage(12, 4, None),
        )

    def test_area_timeline_status_is_independent_of_mission_outcome(self):
        # Android processAreaStatus and TimelineItem::isSkippedEvent.
        for kind in ("room", "zone"):
            event: TimelineEventFields = {"type": kind, "ts": 10, "ets": 20}
            if kind == "room":
                event["room"] = {"pmapId": "floor", "pmapvId": "v", "rid": "3"}
                area = event["room"]
            else:
                event["zone"] = {"pmapId": "floor", "pmapvId": "v", "zid": "3"}
                area = event["zone"]
            row: HistoryRecord = {
                **MISSION,
                "nMssn": 1,
                "startTime": 0,
                "done": "ok",
                "timeline": {"finEvents": [event]},
            }
            for code, expected in (
                (None, None),
                (0, VisitStatus.COMPLETE),
                (1, VisitStatus.COMPLETE),
                (2, VisitStatus.ERROR),
                (3, VisitStatus.ERROR),
                (4, VisitStatus.UPCOMING),
                (5, VisitStatus.ERROR),
                (6, VisitStatus.ERROR),
                (7, VisitStatus.SKIPPED),
                (8, VisitStatus.SKIPPED),
                (99, None),
            ):
                with self.subTest(kind=kind, code=code):
                    if code is not None:
                        area.update(status=code, passCount=0)
                    (mission,) = parse_mission_history([row])
                    (visit,) = present(mission.visits)
                    self.assertIs(mission.outcome, MissionOutcome.COMPLETED)
                    self.assertIs(visit.status, expected)
                    self.assertEqual(visit.status_code, code)
                    self.assertEqual(
                        visit.pass_count, None if code is None else 0
                    )
            area["status"] = False
            self.assertRaisesRegex(
                TypeError, "area status", parse_mission_history, [row]
            )

    def test_polygon_and_waypoint_targets_keep_their_own_ids_and_geometry(
        self,
    ):
        # Constructed from Ruby TLReporterV2 polygon, waypoint and travel writers.
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Hall"}]
                    },
                }
            ],
            robot_id="unit",
        )
        version = MapVersion("floor", "v")
        floor: MapVersionFields = {"pmapId": "floor", "pmapvId": "v"}
        polygon: PolygonFields = {
            **floor,
            "polyid": "3",
            "rid": "3",
            "poly": [[[0, 1.5], [-2, 0], [1, 0], [0, 1.5]]],
        }
        waypoint: WaypointFields = {**floor, "wid": "3"}
        events: list[TimelineEventFields] = [
            {"type": "waypoint", "ts": 30, "ets": 32, "waypoint": waypoint},
            {
                "type": "travel",
                "ts": 20,
                "ets": 30,
                "travel": {**waypoint, "dest": "waypoint"},
            },
            {"type": "poly", "ts": 5, "ets": 20, "poly": polygon},
            {
                "type": "travel",
                "ts": 0,
                "ets": 5,
                "travel": {**floor, "dest": "poly", "polyid": "3"},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ],
            robot_id="unit",
            smart_maps=maps,
        )
        live = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": events,
                "event": [events[2]],
                "futureEvents": [{"type": "waypoint", "waypoint": waypoint}],
            },
            robot_id="unit",
            smart_maps=maps,
        )
        expected_polygon = PolygonTarget(
            version,
            "3",
            (((0, 1.5), (-2, 0), (1, 0), (0, 1.5)),),
            "3",
            "Hall",
        )
        expected_waypoint = WaypointTarget(version, "3")
        for report in (job, live):
            first, second = present(report.target_visits)
            self.assertEqual(first.elapsed, timedelta(seconds=15))
            self.assertEqual(first.target, expected_polygon)
            self.assertEqual(second.target, expected_waypoint)
            self.assertEqual(report.visits, ())
            self.assertEqual(report.travel_time, timedelta(seconds=15))
            self.assertEqual(
                [event.travel for event in present(report.intervals)],
                [
                    TravelDetails(
                        TravelDestination.POLYGON, None, None, version, "3"
                    ),
                    TravelDetails(
                        TravelDestination.WAYPOINT, None, None, version, "3"
                    ),
                ],
            )
        (current,) = present(live.current_events)
        (future,) = present(live.future_events)
        self.assertIs(current.kind, TimelineMarker.POLYGON)
        self.assertIs(future.kind, TimelineMarker.WAYPOINT)
        self.assertEqual(current.target, expected_polygon)
        self.assertEqual(future.target, expected_waypoint)

    def test_polygon_without_active_room_or_resolved_polygon(self):
        target: PolygonFields = {
            "pmapId": "floor",
            "pmapvId": "v",
            "rid": "-1",
        }
        event: TimelineEventFields = {
            "type": "poly",
            "ts": 1,
            "ets": 2,
            "poly": target,
        }
        report = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": [
                    event,
                    {**event, "poly": {**target, "poly": []}},
                ],
            },
            robot_id="unit",
        )
        first, second = present(report.target_visits)
        version = MapVersion("floor", "v")
        self.assertEqual(
            first.target, PolygonTarget(version, None, None, None, None)
        )
        self.assertEqual(
            second.target, PolygonTarget(version, None, (), None, None)
        )

    def test_travel_keeps_dock_reason_separate_from_status_and_area(self):
        events: list[TimelineEventFields] = [
            {
                "type": "travel",
                "ts": 0,
                "ets": 3,
                "travel": {"dest": "dock", "status": 2, "reason": 0},
            },
            {
                "type": "travel",
                "ts": 3,
                "ets": 6,
                "travel": {"dest": "room", "status": 0},
            },
            {"type": "travel", "ts": 6, "ets": 9, "travel": {"dest": "poly"}},
            {
                "type": "travel",
                "ts": 9,
                "ets": 10,
                "travel": {"dest": "future", "reason": 75},
            },
            {"type": "travel", "ts": 10, "ets": 11},
        ]
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        self.assertEqual(
            [event.travel for event in present(run.intervals)],
            [
                TravelDetails(TravelDestination.DOCK, 2, 0),
                TravelDetails(TravelDestination.ROOM, 0, None),
                TravelDetails(TravelDestination.POLYGON, None, None),
                TravelDetails("future", None, 75),
                None,
            ],
        )
        self.assertEqual(run.visits, ())
        self.assertEqual(run.travel_time, timedelta(seconds=11))

    def test_dock_return_reasons_follow_android_detailed_mission_status(self):
        for code, reason in (
            (0, DockReturnReason.RECHARGE),
            (1, DockReturnReason.END_MISSION),
            (2, DockReturnReason.EMPTY_BIN),
            (3, DockReturnReason.RELOCALIZE),
            (4, DockReturnReason.ERROR_ENDING_MISSION),
            (5, DockReturnReason.TANK_LOW),
            (6, DockReturnReason.USER_ENDED_MISSION),
            (7, DockReturnReason.ERROR_MAY_RESUME),
            (8, DockReturnReason.PLAN_PATH),
            (9, DockReturnReason.UNKNOWN),
            (10, DockReturnReason.REFILL_TANK),
            (11, DockReturnReason.WASH_PAD),
            (57, DockReturnReason.UNKNOWN),
        ):
            with self.subTest(code=code):
                event: TimelineEventFields = {
                    "type": "travel",
                    "ts": 20,
                    "travel": {"dest": "dock", "reason": code},
                }
                timeline = parse_mission_timeline(
                    {**TIMELINE, "event": [event]},
                    robot_id="unit",
                )
                trip = present(timeline.active_dock_return)
                self.assertIs(trip.dock_reason, reason)
                self.assertEqual(trip.reason_code, code)
                self.assertIs(reason.ends_mission, code in (1, 4, 6))

    def test_start_and_finish_markers_do_not_interrupt_cleaning(self) -> None:
        # Sapphire simulator mission 108 with the compact publisher's command.
        report: TimelineReport = {
            "ver": "2.5.0",
            "nMssn": 108,
            "cmd": {
                "command": "start",
                "time": 1643362179,
                "initiator": "localApp",
            },
        }
        start: TimelineEventFields = {"type": "start", "ts": 1643362180}
        active = parse_mission_timeline(
            {**report, "event": [start], "finEvents": []}, robot_id="unit"
        )
        self.assertEqual(present(active.active_command).name, "start")
        (marker,) = present(active.current_events)
        self.assertIs(marker.kind, TimelineMarker.START)
        self.assertEqual(
            marker.started_at, datetime.fromtimestamp(1643362180, UTC)
        )
        self.assertIsNone(active.current_interruption)
        finished = parse_mission_timeline(
            {
                **report,
                "event": [{"type": "fin", "ts": 1643363259}],
                "finEvents": [start],
            },
            robot_id="unit",
        )
        self.assertIsNone(finished.current_interruption)
        self.assertIsNone(finished.active_command)
        self.assertEqual(
            present(finished.finish_event).started_at,
            datetime.fromtimestamp(1643363259, UTC),
        )
        self.assertEqual(finished.active_map_versions, frozenset())
        self.assertEqual(
            present(finished.command).timestamp,
            datetime.fromtimestamp(1643362179, UTC),
        )

    def test_only_uninterrupted_current_dock_travel_is_active(self):
        dock: TimelineEventFields = {
            "type": "travel",
            "ts": 15,
            "travel": {"dest": "dock"},
        }
        room: TimelineEventFields = {
            "type": "travel",
            "ts": 10,
            "travel": {"dest": "room", "reason": 1},
        }
        report: TimelineReport = {
            **TIMELINE,
            "finEvents": [{**dock, "ets": 16}],
            "futureEvents": [dock],
        }
        cases: list[list[TimelineEventFields]] = [
            [],
            [room],
            [dock, {"type": "pause"}],
            [{"type": "charge"}, dock],
        ]
        for events in cases:
            with self.subTest(events=events):
                timeline = parse_mission_timeline(
                    {**report, "event": events}, robot_id="unit"
                )
                self.assertIsNone(timeline.active_dock_return)
                self.assertIsNone(
                    timeline.docking_minutes(
                        at=datetime.fromtimestamp(90, UTC)
                    )
                )
        timeline = parse_mission_timeline(
            {**report, "event": [room, dock]}, robot_id="unit"
        )
        first, second = present(timeline.current_events)
        self.assertIsNone(present(first.travel).dock_reason)
        active = present(timeline.active_dock_return)
        self.assertIs(active, second.travel)
        self.assertIsNone(active.dock_reason)

    def test_plan_change_interrupts_a_trip_without_skipping_the_target(
        self,
    ) -> None:
        # Sapphire TimelineHandlers ends open travel with 4 on a plan change.
        timeline = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": [
                    {
                        "type": "travel",
                        "ts": 12,
                        "ets": 16,
                        "travel": {"dest": "room", "status": 4, "rid": "7"},
                    }
                ],
            },
            robot_id="unit",
        )
        (interval,) = present(timeline.intervals)
        trip = present(interval.travel)
        self.assertIs(trip.status_code, TravelStatus.INTERRUPTED)
        self.assertIs(trip.skipped, False)
        self.assertEqual(timeline.visits, ())

    def test_skipped_travel_uses_area_status_only(self):
        trips: list[TravelFields] = [
            {"dest": "room", "status": 3},
            {"dest": "zone", "zid": "3", "status": 0},
            {"dest": "dock", "status": 3, "reason": 3},
            {"dest": "room"},
        ]
        events: list[TimelineEventFields] = [
            {"type": "travel", "ts": n, "ets": n + 1, "travel": trip}
            for n, trip in enumerate(trips)
        ]
        (mission,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        self.assertEqual(
            [present(i.travel).skipped for i in present(mission.intervals)],
            [True, False, None, None],
        )

    def test_timeline_errors_are_independent_of_the_final_report(self):
        errors: list[TimelineEventFields] = [
            {"type": "error", "error": {"value": 216}, "ts": 30, "ets": 60},
            {"type": "error", "error": {"value": 24}, "ts": 15, "ets": 40},
            {"type": "error", "error": {"value": 0}, "ts": 85, "ets": 85},
        ]
        events: list[TimelineEventFields] = [
            *errors,
            {"type": "pause", "ts": 50, "ets": 80},
            {
                "type": "room",
                "ts": 10,
                "ets": 100,
                "room": {"rid": "1", "pmapId": "home", "pmapvId": "v"},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "done": "ok",
                    "pauseId": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        timeline = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": events,
                "event": [
                    {"type": "error", "ts": 101, "error": {"value": 37}}
                ],
            },
            robot_id="unit",
        )
        for report in (timeline, job):
            self.assertEqual(
                [
                    e.error_code
                    for e in present(report.intervals)
                    if e.kind is IntervalKind.ERROR
                ],
                [24, 216, 0],
            )
            self.assertEqual(report.error_time, timedelta(seconds=45))
            self.assertEqual(report.net_visit_time, timedelta(seconds=25))
            self.assertEqual(
                present(report.room_visits)[0].net_elapsed,
                timedelta(seconds=25),
            )
        self.assertEqual(present(timeline.current_events)[0].error_code, 37)
        self.assertIsNone(job.fault)
        self.assertIs(job.outcome, MissionOutcome.COMPLETED)

    def test_firmware_error_classification_is_independent_of_the_report_fault(
        self,
    ):
        events: list[TimelineEventFields] = [
            {
                "type": "error",
                "ts": 1,
                "ets": 8,
                "error": {"value": 24, "type": 1},
            },
            {
                "type": "error",
                "ts": 10,
                "ets": 10,
                "error": {"value": 17, "type": 2},
            },
            {
                "type": "error",
                "ts": 12,
                "ets": 25,
                "error": {"value": 216, "type": 4},
            },
            {
                "type": "error",
                "ts": 26,
                "ets": 27,
                "error": {"value": 9000, "type": 99},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "done": "ok",
                    "pauseId": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        recovery, fatal, refusal, unknown = present(job.intervals)
        self.assertIs(recovery.error_type, TimelineErrorType.RECOVERABLE)
        self.assertIs(present(recovery.fault).reason, FaultReason.NAVIGATION)
        self.assertIs(fatal.error_type, TimelineErrorType.FATAL)
        self.assertIs(present(fatal.fault).reason, FaultReason.PATH_BLOCKED)
        self.assertIs(refusal.error_type, TimelineErrorType.START_REFUSAL)
        self.assertIs(present(refusal.fault).reason, ReadinessReason.BIN_FULL)
        self.assertEqual(unknown.error_type, 99)
        self.assertEqual(unknown.error_code, 9000)
        self.assertIsNone(unknown.fault)
        self.assertIsNone(job.fault)
        self.assertIs(job.outcome, MissionOutcome.COMPLETED)

    def test_current_error_uses_sku_and_preserves_missing_type(self):
        report: TimelineReport = {
            **TIMELINE,
            "event": [{"type": "error", "ts": 2, "error": {"value": 255}}],
        }
        (event,) = present(
            parse_mission_timeline(
                report, robot_id="yard", sku="T72-test"
            ).current_events
        )
        self.assertIsNone(event.error_type)
        fault = present(event.fault)
        self.assertIs(fault.reason, ReadinessReason.NOT_DOCKED)
        self.assertEqual(fault.number, 255)

    def test_localization_preserves_the_initial_and_confirmed_maps(self):
        # Constructed from Ruby TLReporterV2 map writers.
        initial: MapVersionFields = {"pmapId": "first", "pmapvId": "v1"}
        events: list[TimelineEventFields] = [
            {
                "type": "room",
                "ts": 10,
                "ets": 50,
                "room": {**initial, "rid": "3"},
            },
            {
                "type": "reloc",
                "ts": 20,
                "ets": 30,
                "reloc": {"pmapId": "first", "confPmapId": "second"},
            },
            {
                "type": "tentativeLoc",
                "ts": 5,
                "ets": 25,
                "tentativeLoc": {
                    **initial,
                    "confPmapId": "second",
                    "confPmapvId": "v2",
                },
            },
            {
                "type": "tentativeLoc",
                "ts": 40,
                "ets": 40,
                "tentativeLoc": {**initial},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        live = parse_mission_timeline(
            {**TIMELINE, "finEvents": events}, robot_id="unit"
        )
        for report in (job, live):
            tentative, reloc, instant = present(report.intervals)
            self.assertIs(tentative.kind, IntervalKind.TENTATIVE_LOCATION)
            location = present(tentative.localization)
            self.assertEqual(
                location.initial_version,
                MapVersion("first", "v1"),
            )
            self.assertEqual(
                location.confirmed_version,
                MapVersion("second", "v2"),
            )
            self.assertIs(reloc.kind, IntervalKind.RELOCALIZATION)
            relocated = present(reloc.localization)
            self.assertEqual(
                relocated,
                LocalizationDetails("first", None, "second", None),
            )
            self.assertIsNone(relocated.initial_version)
            self.assertIsNone(relocated.confirmed_version)
            self.assertEqual(instant.started_at, instant.ended_at)
            self.assertIsNone(present(instant.localization).confirmed_map_id)
            self.assertEqual(report.localization_time, timedelta(seconds=25))
            self.assertEqual(report.net_visit_time, timedelta(seconds=20))
            self.assertEqual(
                present(report.room_visits)[0].version,
                MapVersion("first", "v1"),
            )

    def test_open_localization_does_not_imply_confirmation(self):
        event: TimelineEventFields = {
            "type": "reloc",
            "ts": 10,
            "reloc": {"pmapId": "floor", "pmapvId": "v"},
        }
        report = parse_mission_timeline(
            {**TIMELINE, "event": [event]}, robot_id="unit"
        )
        (current,) = present(report.current_events)
        location = present(current.localization)
        self.assertEqual(location.initial_version, MapVersion("floor", "v"))
        self.assertIsNone(location.confirmed_version)
        self.assertIsNone(report.localization_time)

    def test_mop_services_in_history_and_live_reports(self):
        # Constructed from Ruby TLReporterV2 start and end records.
        room: VisitFields = {"pmapId": "floor", "pmapvId": "v", "rid": "3"}
        events: list[TimelineEventFields] = [
            {"type": "room", "ts": 0, "ets": 60, "room": room},
            {
                "type": "refill",
                "ts": 10,
                "ets": 20,
                "refill": {"frState": 404, "flAmt": 12, "error": 0},
            },
            {
                "type": "padWash",
                "ts": 15,
                "ets": 30,
                "padWash": {
                    "pwState": 651,
                    "flAmt": 0,
                    "error": 7,
                    "reason": 0,
                },
            },
            {
                "type": "wetOut",
                "ts": 40,
                "ets": 45,
                "wetOut": {"type": 0, "status": 3},
            },
            {
                "type": "padDry",
                "ts": 55,
                "ets": 75,
                "padDry": {"pdState": 7999, "error": 0},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        live = parse_mission_timeline(
            {**TIMELINE, "finEvents": events}, robot_id="unit"
        )
        for report in (job, live):
            refill, wash, wet, dry = present(report.intervals)
            self.assertIs(refill.kind, IntervalKind.REFILL)
            self.assertEqual(
                refill.service,
                MopService(
                    dock_state=DockState.REFILL_COMPLETE,
                    raw_fluid_amount=12,
                    error_code=0,
                ),
            )
            self.assertIs(wash.kind, IntervalKind.PAD_WASH)
            self.assertEqual(
                wash.service,
                MopService(
                    dock_state=DockState.CLEAN_WATER_LOW,
                    error_code=7,
                    raw_fluid_amount=0,
                    wash_reason=0,
                ),
            )
            self.assertIsNone(wash.fault)
            self.assertIs(wet.kind, IntervalKind.PAD_WETTING)
            self.assertEqual(
                wet.service, MopService(wetting_type=0, wetting_status=3)
            )
            self.assertIs(dry.kind, IntervalKind.PAD_DRY)
            self.assertEqual(
                dry.service, MopService(dock_state=7999, error_code=0)
            )
            self.assertEqual(report.mop_service_time, timedelta(seconds=45))
            self.assertEqual(report.net_visit_time, timedelta(seconds=30))
            self.assertEqual(report.error_time, timedelta())

    def test_open_mop_services_have_no_inferred_result(self):
        report = parse_mission_timeline(
            {
                **TIMELINE,
                "event": [{"type": "wetOut", "ts": 10, "wetOut": {"type": 0}}],
                "futureEvents": [{"type": "padDry", "padDry": {}}],
            },
            robot_id="unit",
        )
        (current,) = present(report.current_events)
        self.assertEqual(current.service, MopService(wetting_type=0))
        self.assertEqual(current.started_at, datetime.fromtimestamp(10, UTC))
        (planned,) = present(report.future_events)
        self.assertEqual(planned.service, MopService())
        self.assertIsNone(planned.started_at)
        self.assertIsNone(report.mop_service_time)

    def test_net_visit_time_counts_overlapping_rooms_and_zones_once(self):
        version: MapVersionFields = {"pmapId": "floor", "pmapvId": "v"}
        room: VisitFields = {**version, "rid": "3"}
        zone: VisitFields = {**version, "zid": "3"}
        finished: list[TimelineEventFields] = [
            {"type": "zone", "ts": 30, "ets": 90, "zone": zone},
            {"type": "room", "ts": 10, "ets": 60, "room": room},
            {"type": "room", "ts": 20, "ets": 25, "room": room},
            {"type": "room", "ts": 110, "ets": 130, "room": room},
            {"type": "travel", "ts": 0, "ets": 15},
            {"type": "pause", "ts": 45, "ets": 65},
            {"type": "charge", "ts": 50, "ets": 70},
            {"type": "evac", "ts": 55, "ets": 60},
            {"type": "travel", "ts": 90, "ets": 112},
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "runM": 2,
                    "pauseM": 0,
                    "chrgM": 0,
                    "timeline": {"finEvents": finished},
                }
            ]
        )
        timeline = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": finished,
                "event": [{"type": "room", "ts": 135, "room": room}],
                "futureEvents": [{"type": "zone", "zone": zone}],
            },
            robot_id="unit",
        )
        for report in (job, timeline):
            # Uninterrupted visit spans are [15,45), [70,90) and [112,130).
            self.assertEqual(report.net_visit_time, timedelta(seconds=68))
            self.assertEqual(report.travel_time, timedelta(seconds=37))
            self.assertEqual(len(present(report.room_visits)), 3)
            self.assertEqual(len(present(report.zone_visits)), 1)
        self.assertEqual(job.duration_minutes, 2)
        self.assertEqual(job.cleaning_minutes, 2)

    def test_bin_and_tank_conditions_overlap_service_without_double_counting(
        self,
    ):
        # Constructed from Ruby timeline eventData and Classic event types.
        events: list[TimelineEventFields] = [
            {
                "type": "room",
                "ts": 10,
                "ets": 100,
                "room": {"pmapId": "a", "pmapvId": "v", "rid": "1"},
            },
            {"type": "binFull", "ts": 0, "ets": 30},
            {"type": "evac", "ts": 15, "ets": 25},
            {"type": "tankEmpty", "ts": 60, "ets": 85},
            {"type": "tankEmpty", "ts": 80, "ets": 105},
            {
                "type": "refill",
                "ts": 90,
                "ets": 110,
                "refill": {"frState": 404, "flAmt": 12, "error": 0},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "done": "ok",
                    "timeline": {"finEvents": events},
                }
            ]
        )
        live = parse_mission_timeline(
            {
                **TIMELINE,
                "finEvents": events,
                "event": [{"type": "tankEmpty", "ts": 120}],
            },
            robot_id="unit",
        )
        for report in (job, live):
            self.assertEqual(
                report.interval_time(IntervalKind.BIN_FULL),
                timedelta(seconds=30),
            )
            self.assertEqual(report.tank_empty_time, timedelta(seconds=45))
            self.assertEqual(report.net_visit_time, timedelta(seconds=30))
            self.assertEqual(report.mop_service_time, timedelta(seconds=20))
            self.assertEqual(report.error_time, timedelta())
        self.assertIs(job.outcome, MissionOutcome.COMPLETED)
        current = present(live.current_events)[0]
        self.assertIs(current.kind, IntervalKind.TANK_EMPTY)
        self.assertEqual(current.started_at, datetime.fromtimestamp(120, UTC))

    def test_missing_finished_events_are_distinct_from_no_visits(self):
        cases: list[tuple[FinishedEventFields, timedelta | None]] = [
            ({}, None),
            ({"finEvents": []}, timedelta()),
            (
                {"finEvents": [{"type": "travel", "ts": 0, "ets": 15}]},
                timedelta(),
            ),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                (job,) = parse_mission_history(
                    [
                        {
                            **MISSION,
                            "nMssn": 1,
                            "startTime": 0,
                            "timeline": fields,
                        }
                    ]
                )
                timeline = parse_mission_timeline(
                    {**TIMELINE, **fields}, robot_id="unit"
                )
                self.assertEqual(job.net_visit_time, expected)
                self.assertEqual(timeline.net_visit_time, expected)
                self.assertEqual(timeline.error_time, expected)
                self.assertEqual(timeline.bin_full_time, expected)
                self.assertEqual(timeline.mop_service_time, expected)
                self.assertEqual(job.mop_service_time, expected)
                self.assertEqual(job.localization_time, expected)
                self.assertEqual(
                    job.interval_time(IntervalKind.BIN_FULL), expected
                )
                self.assertEqual(
                    timeline.interval_time(IntervalKind.TANK_EMPTY), expected
                )

    def test_travel_time_counts_union_and_clips_at_visit_boundaries(self):
        events: list[TimelineEventFields] = [
            {"type": "travel", "ts": 35, "ets": 50},
            {
                "type": "room",
                "ts": 10,
                "ets": 40,
                "room": {"rid": "3", "pmapId": "floor", "pmapvId": "v"},
            },
            {"type": "travel", "ts": 5, "ets": 20},
            {"type": "travel", "ts": 0, "ets": 15},
            {"type": "pause", "ts": 15, "ets": 25},
            {"type": "travel", "ts": 45, "ets": 50},
        ]
        row: HistoryRecord = {**MISSION, "nMssn": 1, "startTime": 0, "runM": 2}
        self.assertIsNone(parse_mission_history([row])[0].travel_time)
        row["timeline"] = {"finEvents": []}
        self.assertEqual(
            parse_mission_history([row])[0].travel_time, timedelta()
        )
        row["timeline"]["finEvents"] = events
        (mission,) = parse_mission_history([row])
        (visit,) = present(mission.room_visits)
        self.assertEqual(mission.travel_time, timedelta(seconds=35))
        self.assertEqual(visit.travel_time, timedelta(seconds=15))
        self.assertEqual(visit.net_elapsed, timedelta(seconds=10))
        self.assertEqual(mission.cleaning_minutes, 2)

    def test_area_policy_follows_the_map_revision_through_history_and_live_plans(
        self,
    ):
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "user_pmapv_id": "edit",
                    "active_pmapv_details": {
                        "regions": [
                            {
                                "id": "3",
                                "name": "Den",
                                "policies": {
                                    "odoa_mode": 1,
                                    "disabled_operating_modes": 4,
                                    "override_operating_modes": 0,
                                },
                            }
                        ],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="unit",
        )
        version: MapVersionFields = {"pmapId": "floor", "pmapvId": "v"}
        visit: VisitFields = {**version, "rid": "3"}
        events: list[TimelineEventFields] = [
            {
                "type": "travel",
                "ts": 1,
                "ets": 3,
                "travel": {**visit, "dest": "room"},
            },
            {
                "type": "traversal",
                "ts": 1,
                "ets": 2,
                "traversal": {**visit, "type": "region"},
            },
            {"type": "room", "ts": 3, "ets": 5, "room": visit},
            {
                "type": "zone",
                "ts": 5,
                "ets": 7,
                "zone": {**version, "zid": "3"},
            },
            {
                "type": "room",
                "ts": 7,
                "ets": 9,
                "room": {**visit, "pmapvId": "old"},
            },
            {
                "type": "poly",
                "ts": 9,
                "ets": 11,
                "poly": {**visit, "polyid": "1"},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ],
            robot_id="unit",
            smart_maps=maps,
        )
        room_visit, zone_visit, old_visit = present(job.visits)
        policy = present(room_visit.area_policy)
        self.assertIs(
            policy.obstacle_avoidance, AreaObstacleAvoidance.DOCKS_ONLY
        )
        self.assertIsNone(zone_visit.area_policy)
        self.assertIsNone(old_visit.area_policy)
        (interval,) = present(job.intervals)
        (crossing,) = present(job.room_traversals)
        self.assertIs(crossing.area_type, AreaType.ROOM)
        (polygon,) = present(job.target_visits)
        self.assertEqual(present(interval.travel).area_policy, policy)
        self.assertEqual(crossing.area_policy, policy)
        if not isinstance(polygon.target, PolygonTarget):
            self.fail("Expected a polygon visit")
        self.assertEqual(polygon.target.area_policy, policy)

        plan: PlanFields = {
            **version,
            "type": "regions",
            "ordered": 1,
            "upcoming": [{"type": "rid", "rid": "3"}],
        }
        live = parse_mission_timeline(
            {
                **TIMELINE,
                "event": [events[0], {"type": "plan", "plan": plan}],
                "futureEvents": [events[2]],
            },
            robot_id="unit",
            smart_maps=maps,
        )
        self.assertEqual(present(live.future_events)[0].area_policy, policy)
        self.assertEqual(present(live.area_plan).areas[0].area_policy, policy)
        requested = parse_mission_timeline(
            {
                **TIMELINE,
                "cmd": {
                    "command": "start",
                    "pmap_id": "floor",
                    "user_pmapv_id": "edit",
                    "regions": [{"region_id": "3", "type": "rid"}],
                },
            },
            robot_id="unit",
            smart_maps=maps,
        )
        self.assertEqual(
            present(requested.area_plan).areas[0].area_policy, policy
        )

    def test_room_crossings_preserve_repeats_and_exact_map_scope(self):
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Hall"}],
                        "zones": [{"id": "3", "name": "Table"}],
                    },
                }
            ],
            robot_id="unit",
        )
        region: TraversalFields = {
            "type": "region",
            "pmapId": "floor",
            "pmapvId": "v",
            "rid": "3",
        }
        events: list[TimelineEventFields] = [
            {"type": "traversal", "ts": 16, "ets": 19, "traversal": region},
            {"type": "traversal", "ts": 11, "ets": 11, "traversal": region},
            {
                "type": "traversal",
                "ts": 2,
                "ets": 4,
                "traversal": {**region, "pmapvId": "old"},
            },
            {
                "type": "travel",
                "ts": 10,
                "ets": 20,
                "travel": {"dest": "dock", "reason": 1},
            },
        ]
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                }
            ],
            robot_id="unit",
            smart_maps=maps,
        )
        live = parse_mission_timeline(
            {**TIMELINE, "finEvents": events},
            robot_id="unit",
            smart_maps=maps,
        )
        for report in (job, live):
            old, first, second = present(report.room_traversals)
            self.assertIsNone(old.name)
            self.assertIsNone(old.trip)
            self.assertEqual(old.version, MapVersion("floor", "old"))
            self.assertEqual(first.elapsed, timedelta())
            self.assertEqual(second.elapsed, timedelta(seconds=3))
            self.assertEqual([first.name, second.name], ["Hall", "Hall"])
            self.assertIn("Hall", repr(second))
            (trip,) = present(report.intervals)
            self.assertIs(first.trip, trip)
            self.assertIs(second.trip, trip)
            self.assertIs(
                present(trip.travel).dock_reason, DockReturnReason.END_MISSION
            )
            self.assertEqual(report.travel_time, timedelta(seconds=10))
            self.assertEqual(report.visits, ())
            self.assertEqual(report.net_visit_time, timedelta())

    def test_ambiguous_trip_and_missing_crossing_ids(self):
        crossing: TimelineEventFields = {
            "type": "traversal",
            "ts": 4,
            "ets": 6,
            "traversal": {"type": "region", "pmapId": "map", "pmapvId": "v"},
        }
        events: list[TimelineEventFields] = [
            {"type": "travel", "ts": 1, "ets": 7},
            {"type": "travel", "ts": 2, "ets": 9},
            crossing,
        ]
        (item,) = present(
            parse_mission_timeline(
                {**TIMELINE, "finEvents": events},
                robot_id="unit",
            ).room_traversals
        )
        self.assertIsNone(item.trip)
        self.assertIsNone(item.room_id)
        self.assertIsNone(item.name)
        stale: TimelineEventFields = {
            **events[0],
            "travel": {
                "dest": "room",
                "pmapId": "map",
                "pmapvId": "old",
                "rid": "4",
            },
        }
        (unmatched,) = present(
            parse_mission_timeline(
                {**TIMELINE, "finEvents": [stale, crossing]},
                robot_id="unit",
            ).room_traversals
        )
        self.assertIsNone(unmatched.trip)
        self.assertIsNone(
            parse_mission_timeline(TIMELINE, robot_id="unit").room_traversals
        )

    def test_repeated_room_visits_use_event_times_and_version(self):
        room: VisitFields = {
            "pmapId": "floor",
            "pmapvId": "visit-version",
            "rid": "3",
            "status": 4,
            "passCount": 1,
        }
        events: list[TimelineEventFields] = [
            {"type": "room", "ts": 320, "ets": 347, "room": room},
            {"type": "travel", "ts": 315, "ets": 320},
            {"type": "pause", "ts": 218, "ets": 284},
            {"type": "room", "ts": 65, "ets": 315, "room": room},
        ]
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "pmaps_info": [{"pmap_id": "floor", "pmapv_id": "other"}],
                    "timeline": {"finEvents": events},
                }
            ]
        )
        first, second = present(run.room_visits)
        self.assertEqual(first.version, MapVersion("floor", "visit-version"))
        self.assertEqual((first.room_id, second.room_id), ("3", "3"))
        self.assertEqual(
            first.started_at, datetime(1970, 1, 1, 0, 1, 5, tzinfo=UTC)
        )
        self.assertEqual(first.elapsed, timedelta(seconds=250))
        self.assertEqual(second.elapsed, timedelta(seconds=27))
        self.assertEqual(first.net_elapsed, timedelta(seconds=184))
        self.assertEqual(second.net_elapsed, second.elapsed)
        self.assertEqual(
            [event.kind for event in present(run.intervals)],
            [IntervalKind.PAUSE, IntervalKind.TRAVEL],
        )
        self.assertEqual(second.interruptions, ())
        self.assertEqual((first.status_code, first.pass_count), (4, 1))

    def test_intervals_crossing_visit_boundaries_and_overlapping(self):
        events: list[TimelineEventFields] = [
            {"type": "pause", "ts": 80, "ets": 130},
            {"type": "travel", "ts": 18, "ets": 40},
            {"type": "pause", "ts": 12, "ets": 15},
            {
                "type": "room",
                "ts": 10,
                "ets": 100,
                "room": {
                    "pmapId": "floor",
                    "pmapvId": "v",
                    "rid": "1",
                    "status": 0,
                    "passCount": 1,
                },
            },
            {"type": "pause", "ts": 0, "ets": 20},
        ]
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": events},
                    "pauseId": 0,
                }
            ]
        )
        (visit,) = present(run.room_visits)
        self.assertEqual(visit.elapsed, timedelta(seconds=90))
        self.assertEqual(visit.net_elapsed, timedelta(seconds=40))
        self.assertEqual(run.error_code, 0)

    def test_reversed_interval_is_invalid(self):
        self.assertRaisesRegex(
            ValueError,
            "ends before",
            parse_mission_history,
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {
                        "finEvents": [{"type": "pause", "ts": 12, "ets": 5}]
                    },
                }
            ],
        )

    def test_empty_final_events_and_unknown_outcome(self) -> None:
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "timeline": {"finEvents": []},
                    "done": "other",
                }
            ]
        )
        self.assertEqual(run.room_visits, ())
        self.assertIs(run.outcome, MissionOutcome.UNKNOWN)
        self.assertEqual(run.outcome_code, "other")
        self.assertEqual(run.raw_outcome, "usrEnd")

    def test_empty_history(self):
        self.assertEqual(parse_mission_history([]), [])

    def test_evacuation_during_charging_is_excluded_once(self):
        events: list[TimelineEventFields] = [
            {
                "type": "zone",
                "ts": 10,
                "ets": 100,
                "zone": {
                    "pmapId": "map",
                    "pmapvId": "version",
                    "zid": "1",
                    "status": 1,
                    "passCount": 2,
                },
            },
            {"type": "evac", "ts": 50, "ets": 65},
            {"type": "charge", "ts": 40, "ets": 75},
            {"type": "travel", "ts": 25, "ets": 40},
        ]
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "startTime": 0,
                    "nMssn": 1,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        self.assertEqual(run.room_visits, ())
        (visit,) = present(run.zone_visits)
        self.assertEqual((visit.status_code, visit.pass_count), (1, 2))
        self.assertIs(visit.status_code, VisitCode.INTERMEDIATE_PASS)
        self.assertEqual(visit.elapsed, timedelta(seconds=90))
        self.assertEqual(visit.net_elapsed, timedelta(seconds=40))
        self.assertEqual(
            [x.kind for x in visit.interruptions],
            [
                IntervalKind.TRAVEL,
                IntervalKind.CHARGING,
                IntervalKind.EVACUATION,
            ],
        )

    def test_in_mission_commands_are_instantaneous_and_keep_both_clocks(self):
        # Ruby TLReporterV2 emits a timestamp and a nested command without an end.
        events: list[TimelineEventFields] = [
            {
                "type": "cmd",
                "ts": 90,
                "cmd": {
                    "command": "resume",
                    "time": 88,
                    "initiator": "localApp",
                },
            },
            {
                "type": "cmd",
                "ts": 30,
                "cmd": {"command": "pause", "time": 0, "initiator": "manual"},
            },
            {
                "type": "cmd",
                "ts": 90,
                "cmd": {
                    "command": "skip",
                    "time": 90,
                    "initiator": "localApp",
                },
            },
            {
                "type": "room",
                "ts": 10,
                "ets": 100,
                "room": {"pmapId": "floor", "pmapvId": "v", "rid": "1"},
            },
        ]
        start: CommandPayload = {"command": "start", "time": 5}
        (job,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 5,
                    "cmd": start,
                    "timeline": {"finEvents": events},
                }
            ]
        )
        live = parse_mission_timeline(
            {**TIMELINE, "cmd": start, "finEvents": events},
            robot_id="unit",
        )
        for report in (job, live):
            self.assertEqual(present(report.command).name, "start")
            pause, resume, skip = present(report.command_events)
            self.assertIs(pause.command.name, CommandName.PAUSE)
            self.assertEqual(pause.command.initiator, "manual")
            self.assertEqual(
                pause.recorded_at, datetime.fromtimestamp(30, UTC)
            )
            self.assertEqual(
                pause.command.timestamp, datetime.fromtimestamp(0, UTC)
            )
            self.assertEqual(resume.recorded_at, skip.recorded_at)
            self.assertIs(resume.command.name, CommandName.RESUME)
            self.assertIs(skip.command.name, CommandName.SKIP)
            self.assertEqual(report.intervals, ())
            self.assertEqual(report.net_visit_time, timedelta(seconds=90))

    def test_in_mission_command_targets_resolve_only_for_the_owner(
        self,
    ) -> None:
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "v",
                    "active_pmapv_details": {
                        "regions": [{"id": "1", "name": "Hall"}]
                    },
                }
            ],
            robot_id="unit",
        )
        action: CommandPayload = {
            "command": "skip",
            "time": 20,
            "initiator": "localApp",
            "pmap_id": "floor",
            "pmapv_id": "v",
            "regions": [{"type": "rid", "region_id": "1"}],
        }
        events: list[TimelineEventFields] = [
            {"type": "cmd", "ts": 20, "cmd": {**action, "robot_id": owner}}
            for owner in ("unit", "other")
        ]
        report = parse_mission_timeline(
            {**TIMELINE, "finEvents": events},
            robot_id="unit",
            smart_maps=maps,
        )
        first, second = present(report.command_events)
        self.assertIsNone(report.command)
        self.assertEqual(present(first.command.targets)[0].name, "Hall")
        self.assertIsNone(present(second.command.targets)[0].name)

        (mission,) = parse_mission_history(
            [{**MISSION, "timeline": {"finEvents": events}}],
            robot_id="unit",
        )
        detail = join_mission_details(mission, smart_maps=maps)
        skip, unrelated = present(detail.command_events)
        self.assertEqual(present(skip.command.targets)[0].name, "Hall")
        self.assertIsNone(present(unrelated.command.targets)[0].name)
        self.assertEqual(skip.recorded_at, datetime.fromtimestamp(20, UTC))

    def test_command_event_availability_follows_finished_events(self):
        missing = parse_mission_timeline(TIMELINE, robot_id="unit")
        empty = parse_mission_timeline(
            {**TIMELINE, "finEvents": []}, robot_id="unit"
        )
        self.assertIsNone(missing.command_events)
        self.assertEqual(empty.command_events, ())

    def test_report_time_is_independent_of_start_and_command(self):
        run, earlier = parse_mission_history(
            [
                {**MISSION, "nMssn": 2, "startTime": 90, "timestamp": 100},
                {
                    **MISSION,
                    "nMssn": 1,
                    "timestamp": 120,
                    "missionId": "run-a",
                    "initiator": "manual",
                    "cmd": {"command": "start", "initiator": "localApp"},
                    "numTanks": 0,
                    "eDock": False,
                },
            ]
        )
        self.assertEqual(run.reported_at, datetime.fromtimestamp(120, UTC))
        self.assertIsNone(run.started_at)
        self.assertEqual(run.initiator, "manual")
        self.assertEqual(present(run.command).initiator, "local_app")
        self.assertEqual(run.tanks_used, 0)
        self.assertIs(run.ended_on_dock, False)
        self.assertIn("run-a", repr(run))
        self.assertIsNone(earlier.tanks_used)
        self.assertIsNone(earlier.ended_on_dock)

    def test_dock_endpoints_and_bitmask_are_independent(self):
        first, second = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 3,
                    "startTime": 30,
                    "dockedAtStart": False,
                    "eDock": 1,
                    "flags": 0x400 | 0x20 | 4,
                    "doneM": 0,
                },
                {
                    **MISSION,
                    "nMssn": 2,
                    "startTime": 20,
                    "dockedAtStart": True,
                    "eDock": 0,
                    "flags": 0,
                },
            ]
        )
        self.assertIs(first.started_on_dock, False)
        self.assertIs(first.ended_on_dock, True)
        self.assertEqual(first.done_minutes, 0)
        flags = present(first.flags)
        self.assertIn(MissionFlag.DOCK_KNOWN, flags)
        self.assertIn(MissionFlag.PAUSE_ON_FULL_BIN, flags)
        self.assertNotIn(MissionFlag.BIN_FULL, flags)
        self.assertEqual(int(flags), 1060)
        self.assertIs(second.started_on_dock, True)
        self.assertIs(second.ended_on_dock, False)
        self.assertEqual(second.flags, MissionFlag(0))

    def test_reported_cleaning_mode_and_regional_careful_drive(self) -> None:
        # Mission 108 with Sapphire performance and eco report variants.
        command: CommandPayload = {
            "command": "start",
            "time": 1643362179,
            "initiator": "localApp",
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "ordered": 1,
            "regions": [
                {
                    "region_id": "10",
                    "type": "rid",
                    "params": {"gentleMode": 1},
                },
                {"region_id": "2", "type": "rid"},
                {"region_id": "5", "type": "rid"},
            ],
        }
        (performance,) = parse_mission_history(
            [{**MISSION_108, "flags": 0x1070, "cmd": command}]
        )
        self.assertIn(MissionFlag.NON_AUTO_CLEANING_MODE, performance.flags)
        self.assertIn(MissionFlag.PERFORMANCE_MODE, performance.flags)
        self.assertIn(MissionFlag.PAUSE_ON_FULL_BIN, performance.flags)
        self.assertIn(MissionFlag.CAREFUL_DRIVE, performance.flags)
        request = present(performance.command)
        self.assertIsNone(request.parameters)
        first, second, _ = present(request.targets)
        self.assertIs(present(first.parameters).careful_drive, True)
        self.assertIsNone(second.parameters)

        (eco,) = parse_mission_history([{**MISSION_108, "flags": 0x10}])
        self.assertIs(eco.flags, MissionFlag.NON_AUTO_CLEANING_MODE)

    def test_legacy_double_pass_does_not_establish_a_full_bin_interval(
        self,
    ) -> None:
        # Lewis simulator mission 143 with a constructed double-pass override.
        (run,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "softwareVer": "lewis+3.8.6+fixture",
                    "nMssn": 143,
                    "timestamp": 1642673703,
                    "startTime": 1642671594,
                    "initiator": "localApp",
                    "runM": 33,
                    "durationM": 33,
                    "done": "ok",
                    "done_raw": "ok",
                    "flags": 0x421,
                    "cmd": {
                        "command": "start",
                        "initiator": "localApp",
                        "time": 1642671593,
                        "params": {"twoPass": True, "noAutoPasses": True},
                    },
                    "timeline": {
                        "finEvents": [
                            {
                                "type": "evac",
                                "ts": 1642673598,
                                "ets": 1642673614,
                            }
                        ]
                    },
                }
            ]
        )
        self.assertIn(MissionFlag.AUTOMATIC_PASSES_DISABLED, run.flags)
        self.assertIn(MissionFlag.BIN_FULL, run.flags)
        self.assertIs(
            present(present(run.command).parameters).passes,
            CleaningPasses.DOUBLE,
        )
        self.assertEqual(run.bin_full_time, timedelta())
        self.assertIs(run.outcome, MissionOutcome.COMPLETED)

    def test_android_mission_status_bits(self):
        for code, flag in (
            (1, MissionFlag.BIN_FULL),
            (2, MissionFlag.BIN_REMOVED),
            (4, MissionFlag.DOCK_KNOWN),
            (8, MissionFlag.AUDIO_ACTIVE),
        ):
            (job,) = parse_mission_history(
                [{**MISSION, "nMssn": 1, "startTime": 0, "flags": code}]
            )
            self.assertIs(job.flags, flag)

    def test_pad_and_firmware_belong_to_each_report(self):
        latest, older, unknown = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 3,
                    "timestamp": 30,
                    "detectedPad": "reusableWet",
                    "softwareVer": "v2.0.0",
                },
                {
                    **MISSION,
                    "nMssn": 2,
                    "timestamp": 20,
                    "detectedPad": "dispDry",
                    "softwareVer": "v1.9.9",
                },
                {
                    **MISSION,
                    "nMssn": 1,
                    "timestamp": 10,
                    "detectedPad": "futurePad",
                },
            ]
        )
        self.assertIs(latest.detected_pad, PadCategory.REUSABLE_WET)
        self.assertEqual(latest.software_version, "v2.0.0")
        self.assertIs(older.detected_pad, PadCategory.DISPOSABLE_DRY)
        self.assertEqual(older.software_version, "v1.9.9")
        self.assertEqual(unknown.detected_pad, "futurePad")
