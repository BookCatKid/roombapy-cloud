"""Constructed Classic shadow GET responses."""

import unittest
from datetime import UTC, date, datetime, timedelta

from roombapy_cloud import (
    DockControl,
    MapVersion,
    MissionCycle,
    MissionInitiator,
    MissionPhase,
    PadWetness,
)
from roombapy_cloud.docks import (
    DockCapability,
    DockFields,
    DockMode,
    DockState,
)
from roombapy_cloud.faults import FaultKind, FaultReason, MissionFault
from roombapy_cloud.maps import parse_smart_maps
from roombapy_cloud.pads import PadCategory
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.shadows import (
    BatteryType,
    ComponentVersions,
    FirmwareUpdateStatus,
    MaintenanceFields,
    MapSharingFields,
    MissionStatus,
    MissionStatusFields,
    OffsetEventFields,
    ReportedFields,
    RunCounters,
    ShadowSnapshot,
    parse_current_state,
    parse_hardware,
    parse_identity,
    parse_robot_lifetime,
    parse_settings,
    parse_software,
    parse_unnamed_shadow,
)
from roombapy_cloud.sku import SkuType
from tests.assertions import present
from tests.fixtures import MISSION_STATUS


def reported_snapshot(fields: ReportedFields) -> ShadowSnapshot:
    return {"timestamp": 1, "state": {"reported": fields}}


class ShadowSnapshots(unittest.TestCase):
    def test_live_mission_initiator_is_named(self):
        fields: ReportedFields = {
            "cleanMissionStatus": {**MISSION_STATUS, "initiator": "rmtApp"}
        }
        state = parse_current_state(reported_snapshot(fields))
        self.assertIs(
            present(state.mission).initiator, MissionInitiator.REMOTE_APP
        )

    def test_robot_map_versions_follow_android_assignment_order(self):
        entries = [{"floor": "v1"}, {}, {"other": "v1"}, {"floor": "v2"}]
        snapshot = reported_snapshot({"pmaps": entries})
        state = parse_unnamed_shadow(snapshot).current_state
        self.assertEqual(
            state.map_versions,
            {
                "floor": MapVersion("floor", "v2"),
                "other": MapVersion("other", "v1"),
            },
        )
        self.assertIn("floor", repr(state))

    def test_map_type_checks_use_the_source_revision_and_destination_robot(
        self,
    ):
        first, second, unknown = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": version,
                    "active_pmapv_details": {
                        "active_pmapv": {}
                        if code is None
                        else {"shareability": code}
                    },
                }
                for version, code in (
                    ("one", 0),
                    ("two", 41),
                    ("three", None),
                )
            ],
            robot_id="source",
        )
        snapshot = reported_snapshot(
            {
                "pmapShare": {"copy": [0, 4], "share": [41]},
            }
        )
        robot = parse_unnamed_shadow(
            snapshot, robot_id="destination"
        ).current_state
        self.assertIs(robot.supports_map_copy_type(first), True)
        self.assertIs(robot.supports_map_copy_type(second), False)
        self.assertIs(robot.supports_map_share_type(first), False)
        self.assertIs(robot.supports_map_share_type(second), True)
        self.assertIsNone(robot.supports_map_copy_type(unknown))
        self.assertIsNone(robot.supports_map_share_type(unknown))

        sharing: list[tuple[MapSharingFields, bool | None]] = [
            ({}, None),
            ({"copy": None}, None),
            ({"copy": []}, False),
        ]
        for values, expected in sharing:
            state = parse_current_state(
                reported_snapshot({"pmapShare": values})
            )
            self.assertIs(state.supports_map_copy_type(first), expected)
            self.assertIsNone(state.supports_map_share_type(second))

    def test_boolean_shareability_is_not_a_map_type(self):
        self.assertRaises(
            TypeError,
            parse_smart_maps,
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "one",
                    "active_pmapv_details": {
                        "active_pmapv": {"shareability": True}
                    },
                }
            ],
        )

    def test_registration_and_maintenance_dates_are_independent(self):
        baseline: MaintenanceFields = {
            "date": "2024-02-29",
            "runtime": 90,
            "distance": 0,
            "months": 2,
            "notified": True,
        }
        reported: ReportedFields = {
            "regDate": "2023-12-31",
            "bbrun": {"hr": 2, "min": 30},
            "preventativeMaintenance": {
                "bin": baseline,
                "core": {**baseline, "runtime": 150, "notified": False},
            },
        }
        shadow = parse_unnamed_shadow(reported_snapshot(reported))
        self.assertEqual(
            shadow.current_state.registration_date, date(2023, 12, 31)
        )
        records = present(shadow.lifetime.maintenance)
        self.assertEqual(records["bin"].recorded_on, date(2024, 2, 29))
        self.assertEqual(records["bin"].minutes_since_service, 60)
        self.assertEqual(records["bin"].months, 2)
        self.assertTrue(records["bin"].notified)
        self.assertFalse(records["core"].notified)
        self.assertEqual(records["core"].minutes_since_service, 0)

    def test_service_baseline_without_matching_lifetime_counter(self):
        item: MaintenanceFields = {
            "date": "2022-01-14",
            "runtime": 90,
            "distance": 120,
            "months": 0,
            "notified": False,
        }
        cases: list[RunCounters] = [{}, {"hr": 1, "min": 0}]
        for counters in cases:
            snapshot = reported_snapshot(
                {
                    "bbrun": counters,
                    "preventativeMaintenance": {"extractor": item},
                }
            )
            record = present(parse_robot_lifetime(snapshot).maintenance)[
                "extractor"
            ]
            self.assertEqual(record.runtime_minutes, 90)
            self.assertIsNone(record.minutes_since_service)
            self.assertIsNone(parse_current_state(snapshot).registration_date)

    def test_sapphire_pack_and_lifetime_counters_are_independent(self) -> None:
        # Selected fields from the Classic 7.18 Sapphire simulator.
        current = reported_snapshot(
            {
                "batInfo": {"mDate": "2021-6-21", "cCount": 30},
                "runtimeStats": {"hr": 39, "min": 9},
            }
        )
        stats = reported_snapshot(
            {
                "bbrun": {"nMBStll": 495, "nWStll": 0, "nOvertemps": 0},
                "bbmssn": {"aCycleM": 42, "aMssnM": 57},
                "bbchg": {"nChgOk": 56, "nChgErr": 0},
                "bbchg3": {"nAvail": 194},
                "bbrstinfo": {"nNavRst": 43, "nMobRst": 39},
                "bbswitch": {
                    "nBumper": 43367,
                    "nClean": 136,
                    "nDrops": 909,
                    "nDock": 0,
                    "nSpot": 0,
                },
            }
        )
        hardware = parse_hardware(current)
        self.assertEqual(hardware.battery_manufactured_on, date(2021, 6, 21))
        self.assertEqual(hardware.battery_charge_cycles, 30)
        totals = parse_robot_lifetime(current, statistics=stats)
        self.assertEqual(totals.average_cycle_minutes, 42)
        self.assertEqual(totals.average_minutes_per_job, 57)
        self.assertEqual(totals.completed_charges, 56)
        self.assertEqual(totals.charging_errors, 0)
        self.assertEqual(totals.dockings, 194)
        self.assertEqual(totals.main_brush_stalls, 495)
        self.assertEqual(totals.drive_stalls, 0)
        self.assertEqual(totals.thermal_protection_events, 0)
        self.assertEqual(totals.navigation_boots, 43)
        self.assertEqual(totals.mobility_resets, 39)
        self.assertIsNone(totals.out_of_memory_events)
        self.assertEqual(totals.bumper_presses, 43367)
        self.assertEqual(totals.wheel_drops, 909)
        self.assertEqual(totals.clean_button_presses, 136)
        self.assertEqual(totals.spot_button_presses, 0)
        self.assertEqual(totals.dock_button_presses, 0)

    def test_soho_dirt_counters_do_not_replace_the_aggregate(self) -> None:
        snapshot = reported_snapshot(
            {
                "bbrun": {
                    "nScrubs": 111,
                    "nOpticalDD": 84,
                    "nPiezoDD": 21,
                    "nCBump": 2,
                },
                "bbrstinfo": {"nOomRst": 4},
            }
        )
        totals = parse_unnamed_shadow(snapshot).lifetime
        self.assertEqual(totals.dirt_events, 111)
        self.assertEqual(totals.optical_dirt_events, 84)
        self.assertEqual(totals.piezo_dirt_events, 21)
        self.assertEqual(totals.constant_bump_events, 2)
        self.assertEqual(totals.out_of_memory_events, 4)

    def test_unnamed_lifetime_zero_and_missing_measurements(self):
        reported: ReportedFields = {
            "bbrun": {"hr": 0, "min": 0, "nScrubs": 0},
            "bbmssn": {"nMssn": 0},
        }
        snapshot = reported_snapshot(reported)
        totals = parse_unnamed_shadow(snapshot).lifetime
        self.assertEqual(totals.runtime_minutes, 0)
        self.assertEqual(totals.cleaning_jobs, 0)
        self.assertEqual(totals.dirt_events, 0)
        self.assertIsNone(totals.average_minutes_per_job)
        self.assertIsNone(totals.area_sqft)
        reported["runtimeStats"] = {"hr": 3, "sqft": 0}
        partial = parse_robot_lifetime(snapshot)
        self.assertIsNone(partial.runtime_minutes)
        self.assertEqual(partial.area_sqft, 0)

    def test_battery_type_distinguishes_unknown_absent_and_explicit_none(self):
        reported: ReportedFields = {}
        snapshot = reported_snapshot(reported)
        self.assertIsNone(parse_hardware(snapshot).battery_type)
        for code, expected in (
            ("None", BatteryType.NONE),
            ("NiMH", BatteryType.NIMH),
            ("BUMBLE", BatteryType.BUMBLE),
        ):
            reported["batteryType"] = code
            self.assertIs(
                parse_unnamed_shadow(snapshot).hardware.battery_type, expected
            )
        reported["batteryType"] = "NewPack-X"
        self.assertEqual(parse_hardware(snapshot).battery_type, "NewPack-X")

    def test_charge_and_docking_reports_are_independent(self):
        reported: ReportedFields = {"bbchg": {"nChgOk": 0, "nChatters": 0}}
        snapshot = reported_snapshot(reported)
        charges = parse_unnamed_shadow(snapshot).lifetime
        self.assertEqual(charges.completed_charges, 0)
        self.assertEqual(charges.dock_contact_chatter_events, 0)
        self.assertIsNone(charges.average_charge_minutes)
        self.assertIsNone(charges.docked_hours)
        del reported["bbchg"]
        reported["bbchg3"] = {"avgMin": 0, "hOnDock": 0, "nAvail": 4}
        docking = parse_robot_lifetime(snapshot)
        self.assertIsNone(docking.completed_charges)
        self.assertEqual(docking.average_charge_minutes, 0)
        self.assertEqual(docking.docked_hours, 0)
        self.assertEqual(docking.dockings, 4)

    def test_job_total_and_outcomes_are_independent(self):
        snapshot = reported_snapshot(
            {
                "bbmssn": {
                    "nMssn": 35,
                    "nMssnOk": 11,
                    "nMssnC": 6,
                    "nMssnF": 15,
                }
            }
        )
        totals = parse_robot_lifetime(snapshot)
        self.assertEqual(totals.cleaning_jobs, 35)
        self.assertEqual(totals.completed_jobs, 11)
        self.assertEqual(totals.cancelled_jobs, 6)
        self.assertEqual(totals.failed_jobs, 15)
        snapshot["state"]["reported"]["bbmssn"] = {"nMssnC": 0}
        partial = parse_robot_lifetime(snapshot)
        self.assertIsNone(partial.cleaning_jobs)
        self.assertIsNone(partial.completed_jobs)
        self.assertEqual(partial.cancelled_jobs, 0)
        self.assertIsNone(partial.failed_jobs)

    def test_offset_transition_and_unused_firmware_slot(self):
        events: list[OffsetEventFields] = [
            {"dt": 60, "off": -240},
            {"dt": 3600, "off": -300},
            {"dt": 0, "off": 0},
        ]

        def snapshot(epoch: int):
            return parse_current_state(
                {
                    "timestamp": epoch,
                    "state": {"reported": {"tz": {"events": events}}},
                }
            )

        state = snapshot(3599)
        self.assertEqual(
            present(state.local_time).isoformat(), "1969-12-31T20:59:59-04:00"
        )
        transition = datetime(1970, 1, 1, 1, tzinfo=UTC)
        self.assertEqual(state.next_offset_event_at, transition)
        self.assertEqual(
            present(state.local_time_at(transition)).isoformat(),
            "1969-12-31T20:00:00-05:00",
        )
        self.assertIsNone(snapshot(3600).next_offset_event_at)
        self.assertEqual(
            present(snapshot(3601).local_time).utcoffset(), timedelta(hours=-5)
        )
        self.assertIsNone(snapshot(59).local_time)
        self.assertRaisesRegex(
            ValueError,
            "timezone-aware",
            state.local_time_at,
            datetime(1970, 1, 1),
        )

    def test_offset_limits_zero_and_invalid_reports(self):
        def read(events: list[OffsetEventFields]):
            return parse_current_state(
                reported_snapshot({"tz": {"events": events}})
            )

        for minutes in (-720, 0, 840):
            state = read([{"dt": 0, "off": minutes}])
            self.assertEqual(
                present(state.local_time).utcoffset(),
                timedelta(minutes=minutes),
            )
        invalid: list[list[OffsetEventFields]] = [
            [],
            [{"dt": -1, "off": 0}],
            [{"dt": 1, "off": -721}],
            [{"dt": 1, "off": 841}],
        ]
        for events in invalid:
            with self.subTest(events=events):
                self.assertRaises(ValueError, read, events)
        self.assertRaises(TypeError, read, [{"dt": 0, "off": False}])

    def test_installed_component_versions_are_independent_of_main_release(
        self,
    ):
        parcels = {"machine-learning-parcel": "model-1"}
        reported: ReportedFields = {
            "subModSwVer": {
                "mob": "drive-1",
                "mobBtl": "4.0",
                "nav": "map-2",
                "pwr": "power-3",
                "bmp": "",
                "sft": "safe-4",
                "cam": "camera-5",
                "linux": "os-6",
                "con": "radio-7",
                "parcels": parcels,
            }
        }
        software = parse_unnamed_shadow(
            {
                "timestamp": 1,
                "state": {
                    "reported": reported,
                    "desired": {
                        "softwareVer": "pending",
                        "subModSwVer": {"nav": "future"},
                    },
                },
            }
        ).software
        self.assertIsNone(software.version)
        parcels.clear()
        self.assertEqual(
            software.components,
            ComponentVersions(
                mobility="drive-1",
                mobility_bootloader="4.0",
                navigation="map-2",
                power="power-3",
                safety="safe-4",
                bumper="",
                aoa=None,
                camera="camera-5",
                linux="os-6",
                connectivity="radio-7",
                parcels={"machine-learning-parcel": "model-1"},
            ),
        )

    def test_update_state_codes_follow_the_native_shadow_translation(self):
        for code, status, terminal in (
            (0, FirmwareUpdateStatus.IDLE, True),
            (1, FirmwareUpdateStatus.DOWNLOAD_AVAILABLE, False),
            (2, FirmwareUpdateStatus.READY_TO_INSTALL, False),
            (3, FirmwareUpdateStatus.DOWNLOADING, False),
            (4, FirmwareUpdateStatus.INSTALLING, False),
            (5, FirmwareUpdateStatus.ERROR, True),
            (-1, FirmwareUpdateStatus.ERROR, True),
        ):
            with self.subTest(code=code):
                software = parse_software(
                    reported_snapshot(
                        {"deploymentState": code, "softwareVer": "installed"}
                    )
                )
                self.assertIs(software.update_status, status)
                self.assertIs(status.terminal, terminal)
                self.assertEqual(
                    software.update_error_code,
                    code if status is FirmwareUpdateStatus.ERROR else None,
                )
                self.assertEqual(software.version, "installed")
                self.assertIsNone(software.update_user_initiated)

    def test_update_origin_uses_case_sensitive_prefixes(self):
        for key, expected in (
            ("USER-private", True),
            ("LANG-private", True),
            ("user-private", False),
            ("other-USER-private", False),
        ):
            software = parse_software(reported_snapshot({"deploymentId": key}))
            self.assertEqual(software.update_id, key)
            self.assertIs(software.update_user_initiated, expected)
            self.assertIsNone(software.update_status)
            self.assertIn(key, repr(software))

    def test_native_software_update_time_is_utc(self):
        snapshot: ShadowSnapshot = {
            "timestamp": 0,
            "state": {"reported": {"lastSwUpdate": "2019-09-03 13:00:21"}},
        }
        self.assertEqual(
            parse_software(snapshot).last_updated_at,
            datetime(2019, 9, 3, 13, 0, 21, tzinfo=UTC),
        )

    def test_last_command_is_optional_and_distinct_from_desired(self):
        reports: list[ReportedFields] = [{}, {"lastCommand": {}}]
        for reported in reports:
            snapshot: ShadowSnapshot = {
                "timestamp": 2,
                "state": {
                    "reported": reported,
                    "desired": {"lastCommand": {"command": "start"}},
                },
            }
            self.assertIsNone(parse_software(snapshot).last_command)
        command = present(
            parse_unnamed_shadow(
                {
                    "timestamp": 2,
                    "state": {
                        "reported": {
                            "lastCommand": {
                                "command": "clean",
                                "pmapv_id": "revision",
                            }
                        }
                    },
                }
            ).software.last_command
        )
        self.assertEqual(command.map_version_id, "revision")
        self.assertIsNone(command.user_map_version_id)

    def test_identity_only_shadow_does_not_imply_other_state(self):
        shadow = parse_unnamed_shadow(reported_snapshot({"sku": "Q5-test"}))
        self.assertIs(shadow.identity.sku_type, SkuType.SAPPHIRE)
        self.assertIsNone(shadow.current_state.mission)
        self.assertIsNone(shadow.current_state.battery_percent)
        self.assertIsNone(shadow.software.version)
        self.assertIsNone(shadow.settings.two_pass)

    def test_absent_and_unrecognized_skus(self):
        missing = parse_identity({"timestamp": 0, "state": {"reported": {}}})
        unknown = parse_identity(
            {"timestamp": 0, "state": {"reported": {"sku": "unlisted"}}}
        )
        self.assertIsNone(missing.robot_id)
        self.assertIsNone(missing.sku_type)
        self.assertIs(unknown.sku_type, SkuType.UNKNOWN)
        self.assertEqual(unknown.sku, "unlisted")

    def test_desired_software_is_not_installed(self):
        software = parse_software(
            {
                "timestamp": 0,
                "state": {
                    "reported": {},
                    "desired": {"softwareVer": "pending"},
                },
            }
        )
        self.assertIsNone(software.version)

    def test_fault_numbers_are_scoped_to_the_app_error_family(self):
        for phase, code, kind, number, reason in (
            ("stuck", 1, FaultKind.STUCK, 1, FaultReason.LEFT_WHEEL_OFF_FLOOR),
            (
                "chargingerror",
                101,
                FaultKind.CHARGING,
                1,
                FaultReason.BATTERY_NOT_DETECTED,
            ),
            ("stuck", 4, FaultKind.STUCK, 4, FaultReason.LEFT_WHEEL_STUCK),
            (
                "chgerr",
                104,
                FaultKind.CHARGING,
                4,
                FaultReason.CHARGING_CONTACTS_NEED_CLEANING,
            ),
            (
                "chargingerror",
                103,
                FaultKind.CHARGING,
                3,
                FaultReason.CHARGING,
            ),
            (
                "chargingerror",
                120,
                FaultKind.CHARGING,
                20,
                FaultReason.BATTERY,
            ),
            (
                "stuck",
                36,
                FaultKind.STUCK,
                36,
                FaultReason.BIN_OR_SENSORS_NEED_CLEANING,
            ),
            ("stuck", 74, FaultKind.STUCK, 74, FaultReason.CLEANING_LIMIT),
            (
                "stuck",
                1012,
                FaultKind.STUCK,
                1012,
                FaultReason.VIEWPOINT_UNREACHABLE,
            ),
            (
                "stuck",
                1019,
                FaultKind.STUCK,
                1019,
                FaultReason.INCOMPATIBLE_CLEANING_HEAD,
            ),
            ("stuck", 9999, FaultKind.STUCK, None, FaultReason.UNKNOWN),
            ("chgerr", 122, FaultKind.CHARGING, None, FaultReason.UNKNOWN),
        ):
            with self.subTest(phase=phase, code=code):
                reported: ReportedFields = {
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "phase": phase,
                        "error": code,
                    }
                }
                mission = present(
                    parse_current_state(reported_snapshot(reported)).mission
                )
                self.assertEqual(mission.error_code, code)
                self.assertEqual(
                    mission.fault, MissionFault(kind, number, reason)
                )

    def test_contact_cleaning_is_specific_to_four_charging_errors(self):
        for code in range(101, 122):
            report: ReportedFields = {
                "cleanMissionStatus": {
                    **MISSION_STATUS,
                    "phase": "chargingerror",
                    "error": code,
                }
            }
            state = parse_current_state(reported_snapshot(report))
            mission = present(state.mission)
            fault = present(mission.fault)
            self.assertEqual(fault.number, code - 100)
            self.assertIs(
                fault.reason is FaultReason.CHARGING_CONTACTS_NEED_CLEANING,
                code in (104, 105, 119, 121),
            )

    def test_fault_requires_an_active_phase(
        self,
    ):
        statuses: list[MissionStatusFields] = [
            {**MISSION_STATUS, "phase": "charge", "error": 104},
            {**MISSION_STATUS, "phase": "stop", "error": 2},
            {**MISSION_STATUS, "error": 36},
        ]
        for status in statuses:
            report: ReportedFields = {
                "cleanMissionStatus": status,
                "dock": {"error": 104, "known": True},
            }
            state = parse_current_state(reported_snapshot(report))
            self.assertIsNone(present(state.mission).fault)

    def test_fatal_error_classification_is_scoped_to_the_mission(self):
        for code, fatal in (
            (0, False),
            (6, False),
            (7, True),
            (12, True),
            (13, False),
            (48, True),
            (1010, True),
            (1012, False),
            (1019, True),
        ):
            with self.subTest(code=code):
                report: ReportedFields = {
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "error": code,
                        "notReady": 0,
                    },
                    "dock": {"error": 7, "known": True},
                }
                state = parse_current_state(reported_snapshot(report))
                mission = present(state.mission)
                self.assertIs(mission.error_is_fatal, fatal)
                self.assertIs(mission.readiness, ReadinessReason.NONE)
                self.assertEqual(state.dock_error_code, 7)

    def test_primary_readiness_preserves_unrecognized_codes_and_mission_error(
        self,
    ):
        for code, reason in (
            (0, ReadinessReason.NONE),
            (7, ReadinessReason.BIN_MISSING),
            (11, ReadinessReason.SCHEDULE_CLOCK_UNSET),
            (15, ReadinessReason.INSUFFICIENT_CHARGE),
            (16, ReadinessReason.BIN_FULL),
            (31, ReadinessReason.TANK_LOW),
            (34, ReadinessReason.INVALID_PAD),
            (55, ReadinessReason.NOT_DOCKED),
            (69, ReadinessReason.OFF_DOCK),
            (99, ReadinessReason.UNKNOWN),
            (216, ReadinessReason.UNKNOWN),
            (271, ReadinessReason.FLOOR_TYPE_SENSOR_FAILURE),
        ):
            with self.subTest(code=code):
                report: ReportedFields = {
                    "cleanMissionStatus": {
                        **MISSION_STATUS,
                        "notReady": code,
                        "error": 17,
                    }
                }
                mission = present(
                    parse_current_state(reported_snapshot(report)).mission
                )
                self.assertIs(mission.readiness, reason)
                self.assertEqual(mission.not_ready_code, code)
                self.assertEqual(mission.error_code, 17)
                self.assertIsNone(mission.conditional_readiness)

    def test_conditional_codes_have_their_own_meanings_and_order(self) -> None:
        # Classic 008b5d18 keeps only table matches. Code 16 is primary only.
        codes = [269, 216, 231, 234, 273, 274, 271, 16]
        status: MissionStatusFields = {**MISSION_STATUS, "condNotReady": codes}
        snapshot = reported_snapshot({"cleanMissionStatus": status})
        mission = present(parse_unnamed_shadow(snapshot).current_state.mission)
        self.assertEqual(mission.conditional_not_ready_codes, tuple(codes))
        self.assertEqual(
            mission.conditional_readiness,
            (
                ReadinessReason.OFF_DOCK,
                ReadinessReason.BIN_FULL,
                ReadinessReason.TANK_LOW,
                ReadinessReason.INVALID_PAD,
                ReadinessReason.ROBOT_FLUID_LEVEL_SENSOR_FAILURE,
                ReadinessReason.TANK_FLUID_LEVEL_SENSOR_FAILURE,
                ReadinessReason.FLOOR_TYPE_SENSOR_FAILURE,
            ),
        )

    def test_partial_report_preserves_unknown_phase_and_zero(self) -> None:
        state = parse_current_state(
            {
                "timestamp": 1577836800,
                "state": {
                    "reported": {
                        "batPct": 0,
                        "cleanMissionStatus": {
                            **MISSION_STATUS,
                            "phase": "other",
                            "notReady": 0,
                        },
                        "bin": {"present": False},
                    }
                },
            }
        )
        self.assertEqual(state.timestamp, datetime(2020, 1, 1, tzinfo=UTC))
        self.assertEqual(state.battery_percent, 0)
        mission = present(state.mission)
        self.assertIs(mission.phase, MissionPhase.UNKNOWN)
        self.assertEqual(mission.raw_phase, "other")
        self.assertIs(mission.cycle, MissionCycle.NONE)
        self.assertFalse(mission.known)
        self.assertFalse(mission.active)
        self.assertEqual(mission.not_ready_code, 0)
        self.assertIs(state.bin_present, False)
        self.assertIsNone(state.bin_full)
        self.assertIsNone(state.dock_known)

    def test_robot_tank_low_threshold_and_presence_are_independent(self):
        for level, low in ((0, True), (15, True), (16, False), (100, False)):
            with self.subTest(level=level):
                state = parse_current_state(
                    reported_snapshot({"tankLvl": level})
                )
                self.assertEqual(state.tank_level, level)
                self.assertIs(state.tank_low, low)
                self.assertIsNone(state.tank_present)
        state = parse_current_state(reported_snapshot({"tankPresent": False}))
        self.assertIs(state.tank_present, False)
        self.assertIsNone(state.tank_level)
        self.assertIsNone(state.tank_low)

    def test_refill_permission_comes_from_reported_settings(self):
        snapshot: ShadowSnapshot = {
            "timestamp": 1,
            "state": {"reported": {}, "desired": {"frAllowed": 1}},
        }
        self.assertIsNone(parse_settings(snapshot).refill_allowed)
        snapshot["state"]["reported"]["frAllowed"] = 0
        self.assertIs(parse_settings(snapshot).refill_allowed, False)

    def test_numeric_bin_presence_reaches_dock_mode(self):
        reported: ReportedFields = {
            "bin": {"present": 0},
            "dock": {"state": 301},
        }
        state = parse_current_state(reported_snapshot(reported))
        self.assertIs(
            present(state.dock).evacuation_mode, DockMode.BIN_MISSING
        )
        self.assertIs(state.bin_present, False)
        reported["bin"]["present"] = 1
        state = parse_current_state(
            {"timestamp": 2, "state": {"reported": reported}}
        )
        self.assertIs(state.bin_present, True)
        self.assertIs(present(state.dock).evacuation_mode, DockMode.READY)

    def test_bin_type_and_dock_sku_are_independent_of_presence(self):
        for sku, expected in (
            ("4826446", SkuType.AURORA),
            ("4836446", SkuType.BOULDER),
        ):
            reported: ReportedFields = {
                "bin": {"present": False, "type": "std"},
                "dock": {"known": False, "sku": sku, "pn": "part"},
            }
            state = parse_current_state(reported_snapshot(reported))
            self.assertIs(present(state.dock).sku_type, expected)
            self.assertIs(state.dock_known, False)
            self.assertEqual(state.bin_type, "std")
            self.assertIs(state.bin_present, False)
        state = parse_current_state(
            reported_snapshot({"dock": {"pn": "4826446"}})
        )
        self.assertIsNone(present(state.dock).sku_type)
        self.assertIsNone(state.bin_type)

    def test_dock_error_is_independent_of_mission(self):
        state = parse_current_state(
            {
                "timestamp": 0,
                "state": {"reported": {"dock": {"error": 7, "known": False}}},
            }
        )
        self.assertEqual(state.dock_error_code, 7)
        self.assertIs(state.dock_known, False)
        self.assertIsNone(state.mission)
        self.assertIsNone(state.battery_percent)
        self.assertIsNone(state.bin_present)

    def test_dock_functions_and_unknown_state_are_preserved(self):
        status = present(
            parse_current_state(
                reported_snapshot(
                    {
                        "dock": {
                            "known": 1,
                            "id": "base",
                            "sku": "4816446",
                            "pn": "part",
                            "fwVer": "version",
                            "fwVerSec": "secondary",
                            "cap": {"pw": 1, "pd": 0, "fr": 1},
                            "state": 353,
                            "frState": 403,
                            "pwState": 602,
                            "pdState": 809,
                            "tankLvl": 0,
                        }
                    }
                )
            ).dock
        )
        self.assertIs(status.known, True)
        self.assertEqual(
            (
                status.dock_id,
                status.sku,
                status.part_number,
                status.firmware_version,
                status.secondary_firmware_version,
            ),
            ("base", "4816446", "part", "version", "secondary"),
        )
        self.assertEqual(
            status.capabilities,
            {
                DockCapability.EVACUATION,
                DockCapability.FLUID_REPLENISHMENT,
                DockCapability.PAD_WASH,
            },
        )
        self.assertIs(status.state, DockState.BAG_FULL)
        self.assertIs(status.refill_state, DockState.REFILLING)
        self.assertIs(status.pad_wash_state, DockState.WASHING)
        self.assertEqual(status.pad_dry_state, 809)
        self.assertEqual(status.tank_level, 0)
        self.assertIsNone(status.grey_water_level)

    def test_supported_commands_require_a_known_dock_and_reported_features(
        self,
    ):
        def commands(dock: DockFields):
            state = parse_current_state(reported_snapshot({"dock": dock}))
            return present(state.dock).supported_commands

        for invalid in (True, 1.0, "1"):
            self.assertRaises(
                TypeError, commands, {"known": True, "cap": {"pw": invalid}}
            )
        self.assertIsNone(commands({"state": 301}))
        self.assertIsNone(commands({"known": False, "cap": {"fr": 1}}))
        self.assertEqual(commands({"known": True}), frozenset())
        self.assertEqual(
            commands({"known": True, "state": 353, "cap": {"pw": 2, "pd": 0}}),
            {
                DockControl.EVACUATE,
                DockControl.STOP_EVACUATION,
                DockControl.WASH_PAD,
                DockControl.STOP_PAD_WASH,
                DockControl.FLUSH_SLUICE,
            },
        )

    def test_dock_known_flag_accepts_numbers(self):
        state = parse_current_state(reported_snapshot({"dock": {"known": 0}}))
        self.assertIs(state.dock_known, False)

    def test_desired_settings_are_not_reported(self):
        settings = parse_settings(
            {
                "timestamp": 1577836800,
                "state": {
                    "reported": {"childLock": False},
                    "desired": {"childLock": True, "evacAllowed": True},
                },
            }
        )
        self.assertEqual(settings.timestamp, datetime(2020, 1, 1, tzinfo=UTC))
        self.assertIs(settings.child_lock, False)
        self.assertIsNone(settings.evacuation_allowed)

    def test_attached_pad_and_independent_wetness_settings(self):
        snapshot = parse_unnamed_shadow(
            reported_snapshot(
                {
                    "detectedPad": "reusableWet",
                    "padWetness": {"reusable": 2, "disposable": 1},
                    "padDirtyPause": 0,
                    "padDryAllowed": 1,
                    "padWashAllowed": 0,
                }
            )
        )
        self.assertIs(
            snapshot.current_state.detected_pad, PadCategory.REUSABLE_WET
        )
        settings = snapshot.settings
        self.assertIs(settings.reusable_pad_wetness, PadWetness.MODERATE)
        self.assertIs(settings.disposable_pad_wetness, PadWetness.DAMP)
        self.assertIsNone(settings.pad_plate_wetness)
        self.assertIs(settings.pause_on_dirty_pad, False)
        self.assertIs(settings.pad_drying_allowed, True)
        self.assertIs(settings.pad_washing_allowed, False)

    def test_absent_pad_report_and_unknown_pad_values(self):
        for value, expected in (
            ("noPad", PadCategory.NO_PAD),
            ("nopad", PadCategory.NO_PAD),
            ("reusablewet", PadCategory.REUSABLE_WET),
            ("futurePad", "futurePad"),
            ("invalid", PadCategory.INVALID),
        ):
            snapshot = parse_unnamed_shadow(
                reported_snapshot(
                    {
                        "detectedPad": value,
                        "padWetness": {"padPlate": 7},
                    }
                )
            )
            self.assertEqual(snapshot.current_state.detected_pad, expected)
            self.assertEqual(snapshot.settings.pad_plate_wetness, 7)
            self.assertIsNone(snapshot.settings.pad_drying_allowed)
        self.assertIsNone(
            parse_current_state(reported_snapshot({})).detected_pad
        )

    def test_invalid_pad_setting_does_not_enable_a_switch(self):
        self.assertRaises(
            ValueError, parse_settings, reported_snapshot({"padDirtyPause": 2})
        )

    def test_dock_error_ranges_keep_simultaneous_and_unrecognized_codes(self):
        # Classic DockState::isErrorState classifies ranges beyond the named codes.
        for (evacuation, refill, wash, dry), expected in (
            ((301, 403, 602, 707), ()),
            (
                (353, 455, 668, 753),
                (
                    DockState.BAG_FULL,
                    DockState.REFILL_PUMP_FAILURE,
                    DockState.WASH_PAD_MISSING,
                    DockState.PAD_NOT_WASHED,
                ),
            ),
            (
                (399, 550, 670, 757),
                (399, 550, 670, DockState.DRY_COMMUNICATION_FAILURE),
            ),
            ((400, 551, 671, 758), ()),
        ):
            fields: DockFields = {
                "state": evacuation,
                "frState": refill,
                "pwState": wash,
                "pdState": dry,
                "error": 0,
            }
            state = parse_current_state(reported_snapshot({"dock": fields}))
            self.assertEqual(present(state.dock).error_states, expected)
            self.assertEqual(state.dock_error_code, 0)

    def test_water_warnings_apply_only_to_ready_functions(self):
        for tank, grey, refill, wash in (
            (30, 70, DockMode.READY_LOW_WATER, DockMode.READY_LOW_WATER),
            (31, 70, DockMode.READY, DockMode.READY_GREY_WATER_HIGH),
            (31, 69, DockMode.READY, DockMode.READY),
        ):
            dock = present(
                parse_current_state(
                    reported_snapshot(
                        {
                            "dock": {
                                "frState": 401,
                                "pwState": 601,
                                "tankLvl": tank,
                                "gwTankLvl": grey,
                            }
                        }
                    )
                ).dock
            )
            self.assertIs(dock.refill_mode, refill)
            self.assertIs(dock.pad_wash_mode, wash)
            self.assertIsNone(dock.pad_dry_mode)

    def test_evacuation_warnings_are_independent_of_action_mode(self) -> None:
        # Classic DockStatusProvider and the matching evac_dock_status strings.
        for code, expected, mode in (
            (300, DockState.UNKNOWN, None),
            (301, DockState.READY, DockMode.READY),
            (352, DockState.SEALING_PROBLEM, DockMode.ERROR),
            (355, DockState.BAG_NEARLY_FULL, DockMode.READY),
        ):
            state = parse_current_state(
                reported_snapshot({"dock": {"state": code}})
            )
            dock = present(state.dock)
            self.assertIs(dock.state, expected)
            self.assertIs(dock.evacuation_mode, mode)

    def test_classic_dock_modes_preserve_completion_and_fault_details(self):
        # Constructed from the four Android DockStatusProvider branches.
        for (evacuation, refill, wash, dry), expected in (
            (
                (303, 404, 603, 703),
                (
                    DockMode.IN_PROGRESS,
                    DockMode.IN_PROGRESS,
                    DockMode.COMPLETE,
                    DockMode.COMPLETE,
                ),
            ),
            (
                (353, 402, 604, 706),
                (
                    DockMode.BAG_FULL,
                    DockMode.STARTING,
                    DockMode.WETTING,
                    DockMode.INTERRUPTED_BY_USER,
                ),
            ),
            (
                (355, 457, 607, 707),
                (
                    DockMode.READY,
                    DockMode.UNAVAILABLE,
                    DockMode.FLUSHING,
                    DockMode.UNAVAILABLE,
                ),
            ),
            (
                (351, 450, 654, 750),
                (
                    DockMode.CLOGGED,
                    DockMode.ERROR,
                    DockMode.ERROR,
                    DockMode.ERROR,
                ),
            ),
            ((300, 400, 600, 700), (None, DockMode.UNAVAILABLE, None, None)),
        ):
            fields: DockFields = {
                "state": evacuation,
                "frState": refill,
                "pwState": wash,
                "pdState": dry,
                "tankLvl": 0,
            }
            dock = present(
                parse_current_state(reported_snapshot({"dock": fields})).dock
            )
            self.assertEqual(
                (
                    dock.evacuation_mode,
                    dock.refill_mode,
                    dock.pad_wash_mode,
                    dock.pad_dry_mode,
                ),
                expected,
            )
            self.assertEqual(
                (
                    dock.state,
                    dock.refill_state,
                    dock.pad_wash_state,
                    dock.pad_dry_state,
                ),
                (evacuation, refill, wash, dry),
            )

    def test_pad_drying_estimate_is_an_instant_relative_to_snapshot(self):
        # Constructed boundary cases for the Classic countdown's unsigned comparison.
        for offset, expected in (
            (-1, None),
            (0, timedelta(0)),
            (90, timedelta(seconds=90)),
            (86400, timedelta(days=1)),
            (86401, None),
        ):
            with self.subTest(offset=offset):
                state = parse_current_state(
                    {
                        "timestamp": 1577836800,
                        "state": {
                            "reported": {
                                "dock": {
                                    "pdState": 702,
                                    "pdEndTm": 1577836800 + offset,
                                }
                            }
                        },
                    }
                )
                self.assertEqual(state.pad_dry_remaining, expected)
                dock = present(state.dock)
                self.assertEqual(
                    dock.pad_dry_ends_at,
                    None
                    if expected is None
                    else datetime(2020, 1, 1, tzinfo=UTC) + expected,
                )
                self.assertIs(dock.pad_dry_state, DockState.DRYING)

    def test_pad_drying_estimate_requires_active_state_and_reported_deadline(
        self,
    ):
        reports: list[DockFields] = [
            {"pdState": 702},
            {"pdEndTm": 200},
            {"pdState": 703, "pdEndTm": 200},
            {"pdState": 706, "pdEndTm": 200},
        ]
        for dock in reports:
            state = parse_unnamed_shadow(
                {
                    "timestamp": 100,
                    "state": {
                        "reported": {"dock": dock},
                        "desired": {"dock": {"pdEndTm": 300, "pdState": 702}},
                    },
                }
            ).current_state
            self.assertIsNone(present(state.dock).pad_dry_ends_at)
            self.assertIsNone(state.pad_dry_remaining)


class MissionTimers(unittest.TestCase):
    def read(
        self, status: MissionStatusFields, *, sku: str | None = None
    ) -> MissionStatus:
        reported: ReportedFields = {"cleanMissionStatus": status}
        if sku is not None:
            reported["sku"] = sku
        return present(
            parse_current_state(
                {"timestamp": 1000, "state": {"reported": reported}}
            ).mission
        )

    def test_classic_mission_phases(self) -> None:
        # Classic 7.18 phase table, including both charging error spellings.
        for raw, expected in (
            ("hmPostMsn", MissionPhase.POST_MISSION_DOCK_RETURN),
            ("hmMidMsn", MissionPhase.MID_MISSION_CHARGING),
            ("hmUsrDock", MissionPhase.USER_DOCK_COMMAND),
            ("hmUsrChrg", MissionPhase.USER_CHARGE_COMMAND),
            ("chgerr", MissionPhase.CHARGING_ERROR),
            ("chargingerror", MissionPhase.CHARGING_ERROR),
            ("padWash", MissionPhase.WASHING_PAD),
            ("refill", MissionPhase.REFILLING),
            ("evac", MissionPhase.EVACUATING),
        ):
            with self.subTest(raw=raw):
                status = self.read({**MISSION_STATUS, "phase": raw})
                self.assertIs(status.phase, expected)
                self.assertEqual(status.raw_phase, raw)
                self.assertTrue(status.known)
                self.assertTrue(status.active)

    def test_elapsed_and_expiry_round_in_opposite_directions(self):
        for cycle in ("clean", "quick", "spot", "train", "tidy"):
            with self.subTest(cycle=cycle):
                mission = self.read(
                    {
                        **MISSION_STATUS,
                        "cycle": cycle,
                        "phase": "stuck",
                        "mssnStrtTm": 881,
                        "mssnM": 9,
                        "expireTm": 1061,
                        "expireM": 8,
                        "rechrgTm": 1120,
                        "rechrgM": 7,
                    }
                )
                self.assertEqual(
                    mission.started_at, datetime.fromtimestamp(881, UTC)
                )
                self.assertEqual(
                    mission.expires_at, datetime.fromtimestamp(1061, UTC)
                )
                self.assertEqual(mission.elapsed_minutes, 1)
                self.assertEqual(mission.mission_minutes, 9)
                self.assertEqual(mission.minutes_until_expiry, 2)
                self.assertIsNone(mission.minutes_until_recharged)
                self.assertIsNone(mission.recharge_ends_at)

    def test_charge_and_expiry_are_phase_specific(self):
        for phase in ("charge", "hmMidMsn"):
            with self.subTest(phase=phase):
                mission = self.read(
                    {
                        **MISSION_STATUS,
                        "cycle": "clean",
                        "phase": phase,
                        "expireTm": 1150,
                        "rechrgTm": 1120,
                    }
                )
                self.assertEqual(mission.minutes_until_recharged, 2)
                self.assertEqual(
                    mission.recharge_ends_at, datetime.fromtimestamp(1120, UTC)
                )
                self.assertIsNone(mission.expires_at)
        self.assertIsNone(
            self.read(
                {
                    **MISSION_STATUS,
                    "cycle": "manual",
                    "phase": "stop",
                    "expireTm": 1120,
                }
            ).minutes_until_expiry
        )
        self.assertIsNone(
            self.read(
                {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "run",
                    "expireTm": 1120,
                }
            ).minutes_until_expiry
        )
        self.assertEqual(
            self.read(
                {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "stop",
                    "expireTm": 999,
                }
            ).minutes_until_expiry,
            0,
        )
        self.assertEqual(
            self.read(
                {
                    **MISSION_STATUS,
                    "cycle": "clean",
                    "phase": "charge",
                    "rechrgTm": 1000,
                }
            ).minutes_until_recharged,
            0,
        )

    def test_inactive_and_future_starts_do_not_accumulate_elapsed_time(self):
        for cycle, start in (
            ("none", 1),
            ("dock", 1),
            ("clean", 1001),
            ("clean", 0),
        ):
            with self.subTest(cycle=cycle, start=start):
                self.assertEqual(
                    self.read(
                        {
                            **MISSION_STATUS,
                            "cycle": cycle,
                            "mssnStrtTm": start,
                            "mssnM": 14,
                        }
                    ).elapsed_minutes,
                    0,
                )
        mission = self.read(
            {
                **MISSION_STATUS,
                "cycle": "clean",
                "phase": "stop",
                "mssnStrtTm": 0,
                "expireTm": 0,
                "expireM": 4,
            }
        )
        self.assertIsNone(mission.started_at)
        self.assertIsNone(mission.minutes_until_expiry)

    def test_each_timer_independently_selects_legacy_or_absolute_values(self):
        mission = self.read(
            {
                **MISSION_STATUS,
                "cycle": "clean",
                "phase": "hmMidMsn",
                "mssnM": 5,
                "expireM": 0,
                "rechrgM": 8,
                "rechrgTm": 1001,
            }
        )
        self.assertEqual(mission.elapsed_minutes, 5)
        self.assertEqual(mission.minutes_until_expiry, 0)
        self.assertEqual(mission.minutes_until_recharged, 1)
        self.assertIsNone(mission.started_at)
        missing = self.read(
            {
                **MISSION_STATUS,
                "mssnM": -32768,
                "expireM": -32768,
                "rechrgM": -32768,
            }
        )
        self.assertIsNone(missing.elapsed_minutes)
        self.assertIsNone(missing.minutes_until_expiry)
        self.assertIsNone(missing.minutes_until_recharged)

    def test_legacy_m6_suppresses_inapplicable_countdowns(self):
        for sku, cycle, phase, expected in (
            ("m610820", "none", "run", (0, 0)),
            ("m610820", "clean", "run", (4, 0)),
            ("m610820", "none", "charge", (0, 5)),
            ("m610820", "spot", "stop", (4, 0)),
            ("i710020", "none", "run", (4, 5)),
        ):
            with self.subTest(sku=sku, cycle=cycle, phase=phase):
                mission = self.read(
                    {
                        **MISSION_STATUS,
                        "cycle": cycle,
                        "phase": phase,
                        "expireM": 4,
                        "rechrgM": 5,
                    },
                    sku=sku,
                )
                self.assertEqual(
                    (
                        mission.minutes_until_expiry,
                        mission.minutes_until_recharged,
                    ),
                    expected,
                )
