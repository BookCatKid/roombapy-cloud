"""Optional checks using the official Android 7.18.0 simulator responses."""

import json
import unittest
from calendar import Day
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

import httpx2

from roombapy_cloud import (
    Action,
    ActionState,
    BinType,
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    CommandEventType,
    CommandName,
    DockControl,
    MapCreator,
    MapVersion,
    MissionMapAssociation,
    MissionOutcome,
    NavigationStrategy,
    NotificationAction,
    ObstacleAvoidance,
    OperatingMode,
    PadWetness,
    PassOverlap,
    RobotVoice,
    ScheduledAreas,
    ScheduledCleaning,
    SuctionLevel,
    TeamingType,
    VacuumPower,
    VisitStatus,
    export_map_svg,
    join_mission_run,
    resolve_floor,
    resolve_room,
    resolve_zone,
    robot_actions,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import AccountRobot, read_inventory
from roombapy_cloud.commands import (
    AreaTarget,
    AreaType,
    CommandParameters,
    CommandPayload,
)
from roombapy_cloud.controls import ControlClient, RobotPreferences
from roombapy_cloud.docks import DockCapability, DockMode, DockState
from roombapy_cloud.durations import EstimateConfidence
from roombapy_cloud.faults import FaultKind, FaultReason, MissionFault
from roombapy_cloud.favorites import FavoriteRecord, parse_favorites
from roombapy_cloud.geometry import (
    EscapeEventType,
    FloorType,
    MapDocument,
    MapObjectType,
    MapPoint,
    MapPose,
    parse_map_geometry,
)
from roombapy_cloud.lights import ChargingLightPattern
from roombapy_cloud.maps import (
    AreaObstacleAvoidance,
    MapEstimate,
    MapRecord,
    RoomType,
    SmartMap,
    ZoneExtent,
    ZoneType,
    parse_smart_maps,
)
from roombapy_cloud.missions import (
    AreaCoverage,
    DockReturnReason,
    HistoryRecord,
    IntervalKind,
    MapVersionFields,
    MissionFlag,
    TimelineMarker,
    TimelineReport,
    TravelDestination,
    TravelStatus,
    VisitCode,
    VisitFields,
    join_mission_details,
    parse_mission_history,
    parse_mission_timeline,
)
from roombapy_cloud.notifications import (
    NotificationKind,
    NotificationResponse,
    NotificationState,
)
from roombapy_cloud.pads import PadCategory
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.scores import (
    CleanScoreReport,
    MapScores,
    parse_clean_scores,
)
from roombapy_cloud.shadows import (
    BatteryType,
    FirmwareUpdateOrigin,
    FirmwareUpdateStatus,
    ShadowSnapshot,
    parse_connectivity,
    parse_current_state,
    parse_hardware,
    parse_identity,
    parse_robot_lifetime,
    parse_schedule,
    parse_services,
    parse_settings,
    parse_software,
)
from roombapy_cloud.teaming import (
    TeamAction,
    TeamConfigurationResponse,
    parse_teaming_configurations,
)
from tests.assertions import present
from tests.publisher import PublisherMock

if TYPE_CHECKING:
    from roombapy_cloud.estimates import TimeEstimateReport
    from roombapy_cloud.registration import RegistrationRecord

APK = Path(__file__).resolve().parents[1] / ".local/android/home.apk"


class CommandRoute(TypedDict):
    commandId: str
    networkList: NotRequired[list[str]]
    httpMethod: NotRequired[str]
    urlPath: NotRequired[str]
    namedShadow: NotRequired[str]
    write: NotRequired[bool]


class CommandConfig(TypedDict):
    commandList: list[CommandRoute]


class ShadowResponse(TypedDict):
    data: ShadowSnapshot


class SimulatorResponses(TypedDict):
    GetThingShadow: ShadowResponse


def simulated_shadow(apk: ZipFile, family: str) -> ShadowSnapshot:
    responses = cast(
        "SimulatorResponses",
        json.loads(apk.read(f"res/raw/{family}_iot_sim_responses.json")),
    )
    return responses["GetThingShadow"]["data"]


def simulated_robot(snapshot: ShadowSnapshot) -> AccountRobot:
    reported = snapshot["state"]["reported"]
    if "sku" not in reported or "cap" not in reported:
        raise AssertionError("Simulator is missing the robot identity")
    (robot,) = read_inventory(
        {
            "robots": {
                "unit": {
                    "sku": reported["sku"],
                    "cap": reported["cap"],
                    "password": "dummy",
                }
            }
        }
    ).robots
    return robot


class Response[T](TypedDict):
    responseBody: T


class TimelineRow(TypedDict):
    cmd: CommandPayload
    nMssn: int
    missionId: NotRequired[str]
    timeline: TimelineReport


class TimelineResponses(TypedDict):
    GetMissionHistory: Response[list[TimelineRow]]


class CleanScoresData(TypedDict):
    clean_scores_data: dict[str, CleanScoreReport]


class FavoritesData(TypedDict):
    favorites_data: list[FavoriteRecord]


class MapResponses(TypedDict):
    AssetPersistentMapInfoTableCommand: Response[list[MapRecord]]
    AssetPersistentMapUmfCommand: Response[list[MapDocument]]
    GetMissionHistory: Response[list[HistoryRecord]]


def simulated_maps(apk: ZipFile, family: str) -> MapResponses:
    return cast(
        "MapResponses",
        json.loads(apk.read(f"res/raw/{family}_pmap_umf_responses.json")),
    )


@unittest.skipUnless(APK.is_file(), "Classic Android APK unavailable")
class AndroidExamples(unittest.TestCase):
    def test_atlantis_daily_schedule_without_map_capabilities(self) -> None:
        with ZipFile(APK) as apk:
            snapshot = simulated_shadow(apk, "atlantis")
        capabilities = simulated_robot(snapshot).capabilities
        self.assertIsNone(capabilities.supports_map_upload)
        self.assertIsNone(capabilities.supports_persistent_maps)
        self.assertTrue(capabilities.supports_navigation_strategy)
        self.assertIs(
            parse_settings(snapshot).navigation_strategy,
            NavigationStrategy.SYSTEMATIC,
        )
        entries = present(parse_schedule(snapshot).entries)
        self.assertEqual(len(entries), 7)
        self.assertTrue(all(not entry.enabled for entry in entries))

    def test_robot_country_and_persistent_passes_across_families(self) -> None:
        with ZipFile(APK) as apk:
            for family, country, no_passes in (
                ("soho", "IN", None),
                ("lewis", "US", False),
                ("san_marino", "US", False),
                ("ruby", "US", False),
                ("sapphire", "US", False),
                ("stingray", "US", False),
                ("topaz", "US", False),
            ):
                with self.subTest(family=family):
                    settings = parse_settings(simulated_shadow(apk, family))
                    self.assertEqual(settings.country_code, country)
                    self.assertIs(
                        settings.persistent_passes_disabled, no_passes
                    )

    def test_optional_services_are_separate_from_current_state(self) -> None:
        with ZipFile(APK) as apk:
            topaz = simulated_shadow(apk, "topaz")
            soho = simulated_shadow(apk, "soho")
        self.assertIs(
            parse_services(topaz).obstacle_avoidance_lite_enabled, False
        )
        self.assertIsNone(parse_services(soho).obstacle_avoidance_lite_enabled)
        self.assertIsNone(parse_services(topaz).subscription_enabled)
        self.assertTrue(parse_current_state(topaz).service_deployment_id)

    def test_reported_careful_drive_is_independent_of_a_mission(self):
        with ZipFile(APK) as apk:
            for family in ("soho", "topaz", "san_marino"):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    cap = parse_identity(snapshot).capabilities
                    settings = parse_settings(snapshot)
                    if family == "san_marino":
                        self.assertIsNone(cap.supports_careful_drive)
                        self.assertIsNone(settings.careful_drive)
                    else:
                        self.assertIs(cap.supports_careful_drive, True)
                        self.assertIs(settings.careful_drive, False)

    def test_readiness_precheck_on_classic_simulators(self):
        with ZipFile(APK) as apk:
            for family, enabled, lead_time in (
                ("topaz", False, timedelta(minutes=30)),
                ("stingray", True, None),
                ("soho", None, None),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    settings = parse_settings(snapshot)
                    self.assertIs(settings.readiness_precheck_enabled, enabled)
                    self.assertEqual(
                        settings.readiness_precheck_lead_time, lead_time
                    )

    def test_reported_robot_names_match_the_simulated_settings(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            route = next(
                c
                for c in config["commandList"]
                if c["commandId"] == "AssetNameCommand,Set"
            )
            assert "namedShadow" in route
            self.assertEqual(route["namedShadow"], "rw-settings")
            assert "networkList" in route and "namedShadow" in route
            self.assertIn("awsIot", route["networkList"])
            for family in (
                "atlantis",
                "lewis",
                "san_marino",
                "ruby",
                "sapphire",
                "stingray",
                "soho",
                "topaz",
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    reported = snapshot["state"]["reported"]
                    self.assertIn("name", reported)
                    self.assertEqual(
                        parse_settings(snapshot).name, reported.get("name")
                    )

    def test_robot_voice_options_across_classic_families(self):
        with ZipFile(APK) as apk:
            for family, count, selected in (
                ("atlantis", None, None),
                ("lewis", 23, None),
                ("san_marino", 23, RobotVoice("en-US")),
                ("ruby", 26, RobotVoice("en-GB")),
                ("sapphire", 26, RobotVoice("en-GB")),
                ("stingray", 24, RobotVoice("en-US")),
                ("soho", 52, RobotVoice("en-US", "1")),
                ("topaz", 52, RobotVoice("en-US", "1")),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    settings = parse_settings(snapshot)
                    self.assertEqual(settings.voice, selected)
                    options = settings.available_voices
                    if count is None:
                        self.assertIsNone(options)
                        continue
                    if options is None:
                        self.fail(f"Missing voice list for {family}")
                    self.assertEqual(len(options), count)
                    if selected:
                        self.assertIn(selected, options)
                    if family in ("soho", "topaz"):
                        self.assertIn(RobotVoice("en-US", "2"), options)

    def test_clean_scores_for_both_simulated_maps(self):
        with ZipFile(APK) as apk:
            data = cast(
                "CleanScoresData",
                json.loads(apk.read("res/raw/clean_score_json_data.json")),
            )["clean_scores_data"]
        expected = {252: [1, 0.15, 0.15, 1, 0.1, 0.35], 264: [0.25, 1, 1]}
        for report in data.values():
            result = parse_clean_scores(report)
            self.assertEqual(result.ranges, (0.4, 0.7))
            (floor,) = result.maps
            if not isinstance(floor, MapScores):
                self.fail(f"Expected map scores, got {floor}")
            self.assertEqual(
                [r.score for r in floor.rooms],
                expected.pop(present(floor.last_processed).number),
            )
        self.assertFalse(expected)

    def test_legacy_service_baselines_and_registration(self):
        with ZipFile(APK) as apk:
            for family, registered, part, runtime, distance, elapsed in (
                ("atlantis", date(2020, 3, 6), "brushes", 301, 0, 0),
                ("lewis", date(2019, 3, 18), "extractor", 6324, 57932, 2416),
                ("san_marino", date(2019, 9, 3), "extractor", 133, 178, 690),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    self.assertEqual(
                        parse_current_state(snapshot).registration_date,
                        registered,
                    )
                    records = present(
                        parse_robot_lifetime(snapshot).maintenance
                    )
                    self.assertEqual(set(records), {"bin", "core", part})
                    for record in records.values():
                        self.assertEqual(record.recorded_on, registered)
                        self.assertEqual(record.runtime_minutes, runtime)
                        self.assertEqual(record.distance_feet, distance)
                        self.assertEqual(record.minutes_since_service, elapsed)
                        self.assertIs(record.notified, False)

    def test_optical_tracking_and_landmarks_are_separate_reports(self) -> None:
        with ZipFile(APK) as apk:
            for family, number, tracking, landmarks, low, high in (
                ("lewis", 234, 7, 24, 90, 0),
                ("san_marino", 35, 0, 36, 100, 0),
                ("ruby", 108, 99, 37, 0, 0),
                ("sapphire", 108, 99, 37, 0, 0),
                ("topaz", 124, 88, 1, 3, 63),
            ):
                with self.subTest(family=family):
                    stats = parse_robot_lifetime(simulated_shadow(apk, family))
                    mission = present(stats.mission_navigation)
                    self.assertEqual(mission.mission_number, number)
                    self.assertEqual(mission.tracking_percent, tracking)
                    self.assertEqual(mission.good_landmarks, landmarks)
                    self.assertEqual(mission.low_surface_quality_percent, low)
                    self.assertEqual(
                        mission.high_surface_quality_percent, high
                    )
                    if family in ("ruby", "sapphire"):
                        self.assertEqual(
                            present(stats.navigation).tracking_percent, 0
                        )
                        self.assertEqual(
                            present(stats.navigation).good_landmarks, 0
                        )
                    elif family == "san_marino":
                        self.assertIsNone(mission.mission_id)
                        self.assertEqual(
                            present(stats.navigation).good_landmarks, 36
                        )

    def test_lifetime_counters_across_classic_families(self):
        with ZipFile(APK) as apk:
            for (
                family,
                minutes,
                area,
                jobs,
                average,
                dirt,
                evacuations,
                outcomes,
            ) in (
                ("atlantis", 301, None, 128, None, None, None, (61, 0, 67)),
                ("lewis", 8740, 46100, 234, 126, 236, 144, (139, 71, 15)),
                ("ruby", 2349, 12400, 108, 57, 0, 67, (49, 43, 14)),
                ("san_marino", 823, 3800, 35, 40, None, None, (11, 6, 15)),
                ("sapphire", 2349, 12400, 108, 57, 0, 67, (49, 43, 14)),
                ("soho", 5803, 29500, 593, 108, 111, 384, (54, 466, 71)),
                ("stingray", 21, 0, 10, 13, 0, 0, (2, 6, 2)),
                ("topaz", 1575, 4300, 124, 36, 13, 63, (54, 49, 21)),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    totals = parse_robot_lifetime(snapshot)
                    self.assertEqual(totals.runtime_minutes, minutes)
                    self.assertEqual(totals.area_sqft, area)
                    self.assertEqual(totals.cleaning_jobs, jobs)
                    self.assertEqual(
                        (
                            totals.completed_jobs,
                            totals.cancelled_jobs,
                            totals.failed_jobs,
                        ),
                        outcomes,
                    )
                    self.assertEqual(totals.average_minutes_per_job, average)
                    self.assertEqual(totals.dirt_events, dirt)
                    self.assertEqual(totals.evacuations, evacuations)

    def test_pack_manufacture_and_sensor_counters_across_families(
        self,
    ) -> None:
        with ZipFile(APK) as apk:
            for family, made, cycles, optical, piezo, oom in (
                ("san_marino", None, None, None, None, None),
                ("lewis", None, None, 10, 0, None),
                ("soho", date(2022, 2, 17), 66, 84, 21, 4),
                ("sapphire", date(2021, 6, 21), 30, 0, 0, None),
                ("stingray", date(2019, 11, 25), 5, 0, 0, None),
                ("topaz", date(2024, 3, 9), 20, 0, 0, 0),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    hardware = parse_hardware(snapshot)
                    totals = parse_robot_lifetime(snapshot)
                    self.assertEqual(hardware.battery_manufactured_on, made)
                    self.assertEqual(hardware.battery_charge_cycles, cycles)
                    self.assertEqual(totals.optical_dirt_events, optical)
                    self.assertEqual(totals.piezo_dirt_events, piezo)
                    self.assertEqual(totals.out_of_memory_events, oom)

    def test_battery_codes_and_board_revisions(self):
        with ZipFile(APK) as apk:
            for family, battery, mobility, navigation in (
                ("atlantis", BatteryType.LITHIUM, None, None),
                ("lewis", BatteryType.F12432832R, 6, 0),
                ("ruby", BatteryType.F12433011, 14, 0),
                ("san_marino", BatteryType.F12432784, 9, 1),
                ("sapphire", BatteryType.F12433011, 14, 0),
                ("soho", BatteryType.F12432712, 8, 1),
                ("stingray", BatteryType.F12433011, 3, 0),
                ("topaz", BatteryType.BST_BUMBLE_R, 14, 200),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    hardware = parse_hardware(snapshot)
                    self.assertIs(hardware.battery_type, battery)
                    self.assertEqual(
                        hardware.mobility_board_revision, mobility
                    )
                    self.assertEqual(
                        hardware.navigation_board_revision, navigation
                    )
                    self.assertEqual(
                        hardware.hardware_revision,
                        0 if family == "atlantis" else None,
                    )

    def test_charging_and_docking_totals(self):
        with ZipFile(APK) as apk:
            for (
                family,
                charges,
                minutes,
                dockings,
                hours,
                knockoffs,
                chatter,
            ) in (
                ("atlantis", None, None, None, None, None, None),
                ("lewis", 89, 86, 344, 6576, 8, 3),
                ("ruby", 56, 83, 194, 1115, 3, 1),
                ("san_marino", 19, 86, 76, 1043, 4, 0),
                ("sapphire", 56, 83, 194, 1115, 3, 1),
                ("soho", 215, 53, 904, 7044, 231, 98),
                ("stingray", 10, 40, 60, 1389, 5, 0),
                ("topaz", 38, 136, 300, 883, 22, 3),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    totals = parse_robot_lifetime(snapshot)
                    self.assertEqual(totals.completed_charges, charges)
                    self.assertEqual(totals.average_charge_minutes, minutes)
                    self.assertEqual(totals.dockings, dockings)
                    self.assertEqual(totals.docked_hours, hours)
                    self.assertEqual(totals.dock_knockoffs, knockoffs)
                    self.assertEqual(
                        totals.dock_contact_chatter_events, chatter
                    )

    def test_robot_time_at_each_simulator_snapshot(self):
        with ZipFile(APK) as apk:
            for family, minutes, next_epoch in (
                ("atlantis", -240, 1619884800),
                ("lewis", None, 1564675200),
                ("ruby", 60, 1648342801),
                ("san_marino", -240, 1572760801),
                ("sapphire", 60, 1648342801),
                ("soho", None, 1696161600),
                ("stingray", 180, 1662033600),
                ("topaz", 120, 1729990801),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    state = parse_current_state(snapshot)
                    self.assertEqual(
                        state.next_offset_event_at,
                        datetime.fromtimestamp(next_epoch, UTC),
                    )
                    if minutes is None:
                        self.assertIsNone(state.local_time)
                    else:
                        self.assertEqual(
                            present(state.local_time).utcoffset(),
                            timedelta(minutes=minutes),
                        )
                    reported = snapshot["state"]["reported"]
                    self.assertIn("timezone", reported)
                    self.assertEqual(
                        parse_settings(snapshot).timezone_name,
                        reported.get("timezone"),
                    )

    def test_topaz_signal_times_are_independent_of_shadow_time(self) -> None:
        with ZipFile(APK) as apk:
            snapshot = simulated_shadow(apk, "topaz")
        link = parse_connectivity(snapshot)
        self.assertEqual(
            link.connection_updated_at,
            datetime(2024, 7, 23, 11, 3, 20, tzinfo=UTC),
        )
        self.assertEqual(
            link.presence_updated_at,
            datetime(2024, 7, 23, 11, 2, 49, tzinfo=UTC),
        )
        self.assertEqual(
            link.echo_updated_at, datetime(2022, 2, 3, 8, 5, 52, tzinfo=UTC)
        )
        self.assertEqual(
            parse_current_state(snapshot).battery_updated_at,
            datetime(2024, 7, 23, 15, 9, 27, tzinfo=UTC),
        )

    def test_connected_robots_retain_previous_disconnect_reason(self):
        with ZipFile(APK) as apk:
            for family, code in (
                ("atlantis", 0),
                ("lewis", 2),
                ("ruby", 2),
                ("san_marino", 0),
                ("sapphire", 2),
                ("soho", 4),
                ("stingray", 8),
                ("topaz", 10001),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    connectivity = parse_connectivity(snapshot)
                    self.assertIs(connectivity.connected, True)
                    self.assertIs(
                        connectivity.present,
                        True if family == "topaz" else None,
                    )
                    self.assertEqual(
                        parse_current_state(snapshot).last_disconnect_code,
                        code,
                    )

    def test_dock_states_and_device_capabilities(self):
        with ZipFile(APK) as apk:
            for family, expected in (
                ("atlantis", None),
                ("lewis", DockState.UNKNOWN),
                ("ruby", DockState.READY),
                ("san_marino", None),
                ("sapphire", DockState.READY),
                ("soho", DockState.READY),
                ("stingray", None),
                ("topaz", DockState.READY),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    state = parse_current_state(snapshot)
                    self.assertIs(
                        state.bin_type,
                        BinType.STANDARD
                        if family in ("soho", "topaz")
                        else None,
                    )
                    self.assertIs(
                        state.lid_open, False if family == "soho" else None
                    )
                    dock = state.dock
                    if dock is None:
                        self.fail(f"Missing dock report for {family}")
                    cap = parse_identity(snapshot).capabilities
                    self.assertIs(
                        cap.supports_smart_clean,
                        True if family in ("ruby", "topaz") else None,
                    )
                    self.assertIs(dock.known, family != "atlantis")
                    self.assertIs(
                        cap.aws_compatible_firmware,
                        family in ("atlantis", "lewis", "san_marino", "soho"),
                    )
                    self.assertIs(dock.state, expected)
                    if family == "sapphire":
                        self.assertEqual(dock.hardware_revision, 0)
                        self.assertEqual(dock.variant_id, 6)
                        self.assertTrue(cap.supports_5ghz_provisioning)
                        self.assertTrue(cap.supports_language_selection)
                        self.assertIs(cap.supports_single_language_ota, False)
                        self.assertIs(cap.supports_multi_language_ota, False)
                        self.assertIs(cap.supports_remote_and_local_ota, False)
                        self.assertTrue(cap.supports_remote_local_and_meta_ota)
                    elif family == "atlantis":
                        self.assertIsNone(dock.hardware_revision)
                        self.assertIsNone(dock.variant_id)
                        self.assertIs(cap.supports_language_selection, False)
                        self.assertTrue(cap.supports_remote_and_local_ota)
                        self.assertIs(
                            cap.supports_remote_local_and_meta_ota, False
                        )
                    if family == "atlantis":
                        self.assertIsNone(dock.supported_commands)
                    elif family == "topaz":
                        self.assertEqual(
                            dock.supported_commands, frozenset(DockControl)
                        )
                    elif family in ("san_marino", "stingray"):
                        self.assertEqual(dock.supported_commands, frozenset())
                    else:
                        self.assertEqual(
                            dock.supported_commands,
                            {
                                DockControl.EVACUATE,
                                DockControl.STOP_EVACUATION,
                            },
                        )
                    if family != "atlantis":
                        self.assertTrue(cap.supports_multiple_schedules)
                    self.assertIs(
                        cap.supports_mission_timeline,
                        True
                        if family
                        in ("ruby", "sapphire", "soho", "stingray", "topaz")
                        else None,
                    )
                    self.assertIs(
                        cap.supports_guided_mapping, family != "atlantis"
                    )
                    self.assertIs(cap.supports_wifi_heat_maps, False)
                    lapis = False if family in ("soho", "topaz") else None
                    self.assertIs(cap.supports_lapis_bin, lapis)
                    self.assertIs(cap.lapis_bin_enabled, lapis)
                    self.assertIs(
                        cap.supports_persistent_maps,
                        None if family == "atlantis" else True,
                    )
                    if family != "atlantis":
                        self.assertTrue(cap.supports_clean_zones)
                        self.assertTrue(cap.supports_room_ordering)
                        self.assertIs(
                            cap.supports_no_mop_zones, family == "topaz"
                        )
                        self.assertIs(
                            cap.supports_area_tags, family in ("soho", "topaz")
                        )
                    if family == "topaz":
                        self.assertEqual(
                            dock.capabilities, frozenset(DockCapability)
                        )
                        self.assertEqual(
                            (dock.tank_level, dock.grey_water_level), (56, 28)
                        )
                        self.assertIs(
                            dock.refill_state, DockState.REFILL_READY
                        )
                        self.assertIs(
                            dock.pad_wash_state, DockState.WASH_READY
                        )
                        self.assertIs(dock.pad_dry_state, DockState.DRY_READY)
                        self.assertIn(
                            "pdEndTm",
                            present(snapshot["state"]["reported"].get("dock")),
                        )
                        self.assertIsNone(dock.pad_dry_ends_at)
                        self.assertIs(dock.evacuation_mode, DockMode.READY)
                        self.assertIs(dock.refill_mode, DockMode.READY)
                        self.assertIs(dock.pad_wash_mode, DockMode.READY)
                        self.assertIs(dock.pad_dry_mode, DockMode.READY)
                        self.assertEqual(dock.error_code, 0)
                        self.assertFalse(cap.supports_teaming)

    def test_action_availability_from_official_simulator_shadows(self):
        with ZipFile(APK) as apk:
            topaz = simulated_shadow(apk, "topaz")
            topaz_robot = simulated_robot(topaz)
            topaz_report = robot_actions(
                topaz_robot,
                parse_current_state(topaz, robot_id=topaz_robot.robot_id),
                parse_settings(topaz, robot_id=topaz_robot.robot_id),
            )
            self.assertIs(topaz_report.child_lock, False)
            for action in (
                Action.START,
                Action.START_MAPPING,
                Action.EVACUATE,
                Action.REFILL,
                Action.WASH_PAD,
                Action.DRY_PAD,
                Action.FLUSH_SLUICE,
                Action.SET_CHILD_LOCK,
            ):
                with self.subTest(topaz_action=action):
                    self.assertTrue(topaz_report[action].available)
            for action in (Action.SPOT, Action.DOCK):
                with self.subTest(topaz_docked=action):
                    self.assertIs(
                        topaz_report[action].state,
                        ActionState.UNAVAILABLE,
                    )

            lewis = simulated_shadow(apk, "lewis")
            lewis_robot = simulated_robot(lewis)
            lewis_report = robot_actions(
                lewis_robot,
                parse_current_state(lewis, robot_id=lewis_robot.robot_id),
                parse_settings(lewis, robot_id=lewis_robot.robot_id),
            )
            self.assertTrue(lewis_report[Action.START].available)
            self.assertTrue(lewis_report[Action.SPOT].available)
            self.assertIs(
                lewis_report[Action.EVACUATE].state,
                ActionState.UNKNOWN,
            )
            self.assertIs(
                lewis_report[Action.SET_CHILD_LOCK].state,
                ActionState.UNKNOWN,
            )

            ruby = simulated_shadow(apk, "ruby")
            ruby_robot = simulated_robot(ruby)
            ruby_report = robot_actions(
                ruby_robot,
                parse_current_state(ruby, robot_id=ruby_robot.robot_id),
                parse_settings(ruby, robot_id=ruby_robot.robot_id),
            )
            self.assertIs(
                ruby_report[Action.SPOT].state, ActionState.UNAVAILABLE
            )
            self.assertTrue(ruby_report[Action.EVACUATE].available)
            self.assertIs(
                ruby_report[Action.REFILL].state, ActionState.UNSUPPORTED
            )

            atlantis = simulated_shadow(apk, "atlantis")
            atlantis_robot = simulated_robot(atlantis)
            atlantis_report = robot_actions(
                atlantis_robot,
                parse_current_state(
                    atlantis, robot_id=atlantis_robot.robot_id
                ),
                parse_settings(atlantis, robot_id=atlantis_robot.robot_id),
            )
            for action in (
                Action.EVACUATE,
                Action.REFILL,
                Action.WASH_PAD,
                Action.DRY_PAD,
                Action.FLUSH_SLUICE,
            ):
                with self.subTest(atlantis_action=action):
                    self.assertIs(
                        atlantis_report[action].state,
                        ActionState.UNSUPPORTED,
                    )

    def test_room_and_zone_coverage_across_passes(self):
        with ZipFile(APK) as apk:
            for family in ("lewis", "ruby", "sapphire", "topaz"):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    jobs = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"]
                    )
                    if family == "lewis":
                        first, second = present(jobs[3].zone_visits)
                        self.assertEqual(
                            (first.pass_count, second.pass_count), (1, 2)
                        )
                        self.assertEqual(
                            first.coverage, AreaCoverage(12, 5, None)
                        )
                        self.assertEqual(
                            second.coverage, AreaCoverage(12, 6, 7)
                        )
                        self.assertEqual(jobs[3].area_sqft, 10)
                        self.assertEqual(
                            sum(
                                v.coverage is None
                                for job in jobs
                                for v in present(job.room_visits)
                            ),
                            77,
                        )
                    else:
                        self.assertEqual(
                            [v.coverage for v in present(jobs[0].room_visits)],
                            [
                                AreaCoverage(70, 41, None),
                                AreaCoverage(34, 21, None),
                                AreaCoverage(86, 50, None),
                            ],
                        )
                        self.assertEqual(jobs[0].area_sqft, 116)

    def test_mission_dirt_counts_keep_zero_and_absence_distinct(self) -> None:
        with ZipFile(APK) as apk:
            for family, number, expected in (
                ("san_marino", 28, None),
                ("ruby", 108, 0),
                ("sapphire", 108, 0),
                ("lewis", 127, 6),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    jobs = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"]
                    )
                    (job,) = (item for item in jobs if item.number == number)
                    self.assertEqual(job.dirt_events, expected)

    def test_wifi_observations_include_zero_minute_runs(self) -> None:
        with ZipFile(APK) as apk:
            for family, number, start, end, channel, shares in (
                ("base", 234, 3, 2, 11, (30, 49, 21, 0, 0)),
                ("lewis", 144, 2, 2, 36, (0, 46, 54, 0, 0)),
                ("san_marino", 36, 4, 4, 11, (100, 0, 0, 0, 0)),
            ):
                data = simulated_maps(apk, family)
                jobs = parse_mission_history(
                    data["GetMissionHistory"]["responseBody"]
                )
                (job,) = (m for m in jobs if m.number == number)
                self.assertEqual(job.wifi_start_bars, start)
                self.assertEqual(job.wifi_end_bars, end)
                self.assertEqual(job.wifi_channel, channel)
                self.assertEqual(job.wifi_histogram, shares)
                if family == "san_marino":
                    self.assertEqual(job.reported_duration_minutes, 0)

    def test_history_keeps_cleaning_time_separate_from_start_refusals(
        self,
    ) -> None:
        with ZipFile(APK) as apk:
            mop = simulated_maps(apk, "san_marino")
            vacuum = simulated_maps(apk, "lewis")
        runs = parse_mission_history(mop["GetMissionHistory"]["responseBody"])
        (stuck,) = (job for job in runs if job.number == 36)
        self.assertIs(stuck.outcome, MissionOutcome.STUCK)
        self.assertEqual(stuck.cleaning_minutes, 0)
        self.assertEqual(stuck.area_sqft, 0)
        self.assertIsNone(stuck.fault)
        self.assertIsNone(stuck.bin_full_time)

        runs = parse_mission_history(
            vacuum["GetMissionHistory"]["responseBody"]
        )
        (cancelled,) = (job for job in runs if job.number == 115)
        self.assertIs(cancelled.outcome, MissionOutcome.CANCELLED)
        self.assertEqual(cancelled.cleaning_minutes, 33)
        self.assertEqual(cancelled.charging_minutes, 720)
        self.assertEqual(cancelled.error_code, 216)
        self.assertIs(
            present(cancelled.fault).reason, ReadinessReason.BIN_FULL
        )
        self.assertEqual(cancelled.bin_full_time, timedelta(seconds=43632))

    def test_history_classifies_incomplete_runs_without_losing_faults(
        self,
    ) -> None:
        with ZipFile(APK) as apk:
            for family, number, error in (
                ("base", 191, 48),
                ("san_marino", 34, 42),
            ):
                data = simulated_maps(apk, family)
                jobs = parse_mission_history(
                    data["GetMissionHistory"]["responseBody"]
                )
                (job,) = (m for m in jobs if m.number == number)
                self.assertIs(job.outcome, MissionOutcome.STUCK)
                self.assertIs(job.completion_status, MissionOutcome.INCOMPLETE)
                self.assertEqual(present(job.fault).number, error)

    def test_history_faults_preserve_final_outcomes(self):
        with ZipFile(APK) as apk:
            for family, expected in (
                (
                    "base",
                    {48: (MissionOutcome.STUCK, FaultReason.PATH_BLOCKED)},
                ),
                (
                    "lewis",
                    {
                        33: (MissionOutcome.STUCK, FaultReason.PATH_BLOCKED),
                        216: (
                            MissionOutcome.CANCELLED,
                            ReadinessReason.BIN_FULL,
                        ),
                        46: (
                            MissionOutcome.LOW_BATTERY,
                            FaultReason.LOW_BATTERY,
                        ),
                    },
                ),
                (
                    "san_marino",
                    {42: (MissionOutcome.STUCK, FaultReason.LOCALIZATION)},
                ),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    reports = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"]
                    )
                    for job in reports:
                        if job.error_code == 0:
                            self.assertIsNone(job.fault)
                        else:
                            assert job.error_code is not None
                            outcome, reason = expected.pop(job.error_code)
                            self.assertIs(job.outcome, outcome)
                            self.assertIs(present(job.fault).reason, reason)
                    self.assertFalse(expected)

    def test_legacy_and_robot_side_history_map_versions(self):
        with ZipFile(APK) as apk:
            for family, mapped in (
                ("base", 56),
                ("san_marino", 19),
                ("lewis", 36),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    jobs = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"]
                    )
                    self.assertEqual(
                        sum(bool(job.maps) for job in jobs), mapped
                    )
                    for job in jobs:
                        if family != "lewis":
                            self.assertIsNone(job.map_changes)
                        if family == "san_marino" and job.maps is None:
                            self.assertEqual(job.robot_maps, ())
                        elif family == "lewis" and job.number in (
                            129,
                            127,
                            118,
                            112,
                        ):
                            first, second = present(job.robot_maps)
                            self.assertEqual((first,), job.maps)
                            self.assertNotEqual(first.map_id, second.map_id)
                        else:
                            self.assertEqual(job.robot_maps, job.maps)

    def test_dock_arrival_is_independent_of_charging_time(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "base")
        history = parse_mission_history(
            data["GetMissionHistory"]["responseBody"]
        )
        jobs = {job.number: job for job in history}
        # Run 177 uses a boolean. Runs 178 and 188 use integer flags.
        self.assertIs(jobs[177].ended_on_dock, True)
        self.assertEqual(jobs[177].charging_minutes, 80)
        self.assertIs(jobs[178].ended_on_dock, True)
        self.assertEqual(jobs[178].charging_minutes, 0)
        self.assertIs(jobs[188].started_on_dock, True)
        self.assertIs(jobs[188].ended_on_dock, False)
        self.assertEqual(jobs[188].charging_minutes, 71)
        self.assertEqual(jobs[188].duration_minutes, 178)

    def test_additional_mapping_run_in_android_history(self):
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "base")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        (command,) = (
            job.command
            for job in jobs
            if job.command
            and job.command.parameters
            and job.command.parameters.additional_mapping
        )
        self.assertEqual(command.name, "train")
        self.assertTrue(command.map_id)
        self.assertIsNone(command.user_map_version_id)

    def test_lewis_scheduled_start_without_a_favorite(self) -> None:
        with ZipFile(APK) as apk:
            schedule = parse_schedule(simulated_shadow(apk, "lewis"))
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        (job,) = (job for job in jobs if job.initiator == "schedule")
        self.assertEqual(job.number, 138)
        self.assertEqual(
            job.started_at, datetime(2022, 1, 15, 18, 0, 27, tzinfo=UTC)
        )
        command = present(job.command)
        self.assertEqual(
            command.timestamp, datetime(2022, 1, 15, 18, tzinfo=UTC)
        )
        self.assertIsNone(command.favorite_id)
        weekend = present(schedule.entries)[0]
        self.assertEqual(weekend.local_time, time(18))
        self.assertEqual(weekend.days, {Day.SATURDAY, Day.SUNDAY})
        self.assertEqual(weekend.command.targets, command.targets)
        self.assertEqual(
            [room.area_id for room in present(command.targets)],
            ["2", "8", "9"],
        )

    def test_lewis_favorites_in_mapped_and_whole_home_history(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        self.assertCountEqual(
            [
                (job.number, job.command.select_all)
                for job in jobs
                if job.command is not None and job.command.favorite_id
            ],
            [(142, False), (134, True), (127, True), (109, True)],
        )

    def test_lewis_continuous_learning_changes(self):
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        changed = {}
        for job in jobs:
            (update,) = present(job.map_changes)
            self.assertEqual((update.version,), job.maps)
            if update.rotated or update.added_space:
                changed[job.number] = (
                    update.added_space,
                    update.robot_orientation_rad,
                )
        self.assertEqual(changed, {143: (False, 3.1415), 126: (True, 3.1415)})

    def test_lewis_bin_full_intervals_are_independent_of_the_mission_result(
        self,
    ):
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        full = [
            event
            for job in jobs
            for event in job.intervals or ()
            if event.kind is IntervalKind.BIN_FULL
        ]
        self.assertEqual(len(full), 40)
        self.assertEqual(
            sum((event.elapsed for event in full), timedelta()),
            timedelta(seconds=59651),
        )
        by_number = {job.number: job for job in jobs}
        for number in (129, 130):
            mission = by_number[number]
            self.assertIn(MissionFlag.PAUSE_ON_FULL_BIN, mission.flags)
            self.assertNotIn(MissionFlag.BIN_FULL, mission.flags)
            self.assertIsNone(present(mission.command).parameters)
        self.assertIs(by_number[130].outcome, MissionOutcome.COMPLETED)
        self.assertEqual(
            by_number[130].bin_full_time,
            timedelta(seconds=63 + 54 + 59 + 79),
        )
        self.assertIs(by_number[129].outcome, MissionOutcome.FULL)
        self.assertEqual(
            by_number[129].bin_full_time,
            timedelta(seconds=63 + 68 + 5375),
        )

    def test_exploration_intervals_have_independent_durations(self) -> None:
        with ZipFile(APK) as apk:
            for family, number, seconds in (
                ("lewis", 135, (226, 6, 448)),
                ("lewis", 119, (0,)),
                ("ruby", 94, (279,)),
            ):
                with self.subTest(family=family, number=number):
                    data = simulated_maps(apk, family)
                    rows = data["GetMissionHistory"]["responseBody"]
                    (job,) = parse_mission_history(
                        [row for row in rows if row["nMssn"] == number]
                    )
                    exploration = [
                        event
                        for event in present(job.intervals)
                        if event.kind is IntervalKind.EXPLORATION
                    ]
                    self.assertEqual(
                        [event.elapsed for event in exploration],
                        [timedelta(seconds=value) for value in seconds],
                    )
                    self.assertEqual(
                        job.interval_time(IntervalKind.EXPLORATION),
                        timedelta(seconds=sum(seconds)),
                    )
                    for event in exploration:
                        self.assertIsNone(event.discovered_room)

    def test_lewis_history_intervals_cover_every_finished_firmware_event(
        self,
    ):
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        counts: dict[str, int] = {}
        for job in jobs:
            for interval in present(job.intervals):
                counts[str(interval.kind)] = (
                    counts.get(str(interval.kind), 0) + 1
                )
        self.assertEqual(
            counts,
            {
                "evac": 60,
                "travel": 169,
                "explore": 23,
                "charge": 45,
                "pause": 9,
                "error": 11,
                "kidnap": 24,
                "binFull": 40,
                "disc": 2,
            },
        )

    def test_lewis_errors_overlap_visits_and_can_precede_a_successful_finish(
        self,
    ):
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        jobs = parse_mission_history(data["GetMissionHistory"]["responseBody"])
        (room,) = present(jobs[15].room_visits)
        self.assertEqual(room.elapsed, timedelta(seconds=1094))
        self.assertIs(room.status_code, VisitCode.REMOVED_FROM_AREA)
        self.assertIs(room.status, VisitStatus.UPCOMING)
        self.assertEqual(room.net_elapsed, timedelta(seconds=894))
        self.assertEqual(jobs[15].error_time, timedelta(seconds=5411))
        self.assertEqual(jobs[15].paused_minutes, 90)
        self.assertEqual(jobs[15].duration_minutes, 105)
        self.assertIs(jobs[8].outcome, MissionOutcome.COMPLETED)
        self.assertIsNone(jobs[8].fault)
        self.assertEqual(jobs[8].error_time, timedelta(seconds=62))
        errors = [
            e
            for e in present(jobs[17].intervals)
            if e.kind is IntervalKind.ERROR
        ]
        self.assertEqual([e.error_code for e in errors], [216, 33])
        self.assertIs(
            present(errors[0].fault).reason, ReadinessReason.BIN_FULL
        )
        self.assertIsNone(errors[0].error_type)
        self.assertIs(
            present(errors[1].fault).reason, FaultReason.PATH_BLOCKED
        )
        self.assertEqual(errors[1].started_at, errors[1].ended_at)
        self.assertEqual(jobs[17].error_time, timedelta(seconds=18))
        self.assertEqual(jobs[17].error_code, 33)
        self.assertIs(jobs[17].last_error_event, errors[1])
        self.assertEqual(jobs[17].completed_visits_after_last_error, ())
        resumed = next(job for job in jobs if job.number == 110)
        last = present(resumed.last_error_event)
        self.assertEqual(last.error_code, 24)
        self.assertEqual(
            [
                (v.started_at - last.ended_at).total_seconds()
                for v in present(resumed.completed_visits_after_last_error)
            ],
            [49, 310, 751, 1528, 1590],
        )
        self.assertIs(resumed.outcome, MissionOutcome.COMPLETED)

    def test_simulated_fault_phases_with_zero_error(self):
        with ZipFile(APK) as apk:
            for family in ("roomba", "topaz"):
                rows = cast(
                    "dict[str, ShadowResponse]",
                    json.loads(
                        apk.read(
                            f"res/raw/{family}_sim_mission_responses.json"
                        )
                    ),
                )
                for name, kind in (
                    ("chargingError", FaultKind.CHARGING),
                    ("lifted", FaultKind.STUCK),
                    ("startRefuse", FaultKind.STUCK),
                    ("pauseError", FaultKind.STUCK),
                ):
                    with self.subTest(family=family, name=name):
                        snapshot: ShadowSnapshot = {
                            "timestamp": 1,
                            "state": rows[name]["data"]["state"],
                        }
                        state = parse_current_state(snapshot)
                        mission = present(state.mission)
                        self.assertEqual(mission.error_code, 0)
                        self.assertEqual(
                            mission.fault,
                            MissionFault(kind, None, FaultReason.UNKNOWN),
                        )

    def test_reported_readiness_and_empty_condition_lists(self):
        with ZipFile(APK) as apk:
            for family in (
                "atlantis",
                "lewis",
                "ruby",
                "san_marino",
                "sapphire",
                "soho",
                "stingray",
                "topaz",
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    mission = present(parse_current_state(snapshot).mission)
                    self.assertIs(mission.readiness, ReadinessReason.NONE)
                    self.assertEqual(
                        mission.conditional_readiness,
                        () if family in ("soho", "topaz") else None,
                    )

    def test_mission_area_in_android_shadows(self) -> None:
        with ZipFile(APK) as apk:
            for family, area in (
                ("atlantis", 0),
                ("lewis", 70),
                ("san_marino", 178),
                ("ruby", None),
                ("sapphire", None),
                ("soho", None),
                ("stingray", None),
                ("topaz", None),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    mission = present(parse_current_state(snapshot).mission)
                    self.assertEqual(mission.area_sqft, area)

    def test_legacy_and_timestamped_mission_clocks(self) -> None:
        with ZipFile(APK) as apk:
            for family, counter, elapsed, recharge in (
                ("atlantis", 83, 0, None),
                ("lewis", 17, 17, 0),
                ("san_marino", 27, 27, 0),
                ("ruby", 0, 0, None),
                ("sapphire", 0, 0, None),
                ("soho", 0, 0, None),
                ("stingray", 0, 0, None),
                ("topaz", 0, 0, None),
            ):
                with self.subTest(family=family):
                    state = parse_current_state(simulated_shadow(apk, family))
                    mission = present(state.mission)
                    later = state.timestamp + timedelta(minutes=5)
                    for reading in (mission, mission.with_timers_at(later)):
                        self.assertEqual(reading.mission_minutes, counter)
                        self.assertEqual(reading.elapsed_minutes, elapsed)
                        self.assertEqual(
                            reading.minutes_until_recharged, recharge
                        )
                        self.assertIsNone(reading.expires_at)

    def test_mop_and_combo_water_reports(self):
        with ZipFile(APK) as apk:
            for family, level in (
                ("san_marino", 100),
                ("stingray", 100),
                ("topaz", 80),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    state = parse_current_state(snapshot)
                    self.assertEqual(state.tank_level, level)
                    expected = True if family == "topaz" else None
                    self.assertIs(state.tank_present, expected)
                    settings = parse_settings(snapshot)
                    self.assertIs(settings.refill_allowed, expected)
                    if family == "san_marino":
                        readiness = present(state.mop_readiness)
                        self.assertTrue(readiness.tank_present)
                        self.assertTrue(readiness.lid_closed)
                        self.assertIs(
                            settings.pass_overlap, PassOverlap.DETAIL_CLEAN
                        )
                    else:
                        self.assertEqual(settings.pass_overlap, 15)
                    self.assertIs(
                        parse_identity(
                            snapshot
                        ).capabilities.supports_pass_overlap,
                        family == "san_marino",
                    )

    def test_reported_switches_in_android_simulators(self):
        with ZipFile(APK) as apk:
            for family, evacuation, light in (
                ("lewis", None, None),
                ("soho", True, 0),
                ("san_marino", None, None),
                ("sapphire", True, None),
                ("ruby", True, None),
                ("stingray", True, None),
                ("topaz", True, 0),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    settings = parse_settings(snapshot)
                    self.assertIs(settings.schedule_on_hold, False)
                    self.assertIs(settings.map_upload_allowed, True)
                    self.assertIs(settings.map_learning_allowed, True)
                    self.assertIs(
                        settings.continuous_learning_allowed,
                        None if family in ("lewis", "san_marino") else True,
                    )
                    self.assertIs(settings.evacuation_allowed, evacuation)
                    self.assertIsNone(settings.tile_scan_allowed)
                    self.assertIs(
                        settings.obstacle_avoidance,
                        ObstacleAvoidance.AUTOMATIC
                        if family in ("ruby", "sapphire", "topaz", "stingray")
                        else None,
                    )
                    self.assertIs(settings.eco_charge, False)
                    self.assertIs(
                        settings.passes,
                        CleaningPasses.SINGLE
                        if family in ("ruby", "sapphire", "topaz")
                        else CleaningPasses.AUTO,
                    )
                    self.assertEqual(settings.charging_light_pattern, light)
                    cap = parse_identity(snapshot).capabilities
                    self.assertIs(cap.supports_very_low_power_mode, True)
                    self.assertIs(
                        cap.supports_obstacle_avoidance,
                        True
                        if family in ("ruby", "sapphire", "topaz")
                        else None,
                    )
                    self.assertIs(
                        cap.supports_tile_scan,
                        True if family == "soho" else None,
                    )
                    self.assertIs(
                        settings.wifi_device_localization_allowed,
                        {"lewis": True, "stingray": False}.get(family),
                    )
                    self.assertIs(
                        settings.ble_device_localization_allowed,
                        False if family == "stingray" else None,
                    )
                    self.assertIs(
                        cap.supports_wifi_device_localization,
                        True if family in ("lewis", "stingray") else None,
                    )
                    self.assertIs(
                        cap.supports_ble_device_localization,
                        True if family == "stingray" else None,
                    )

    def test_pad_reports_and_wetness(self):
        with ZipFile(APK) as apk:
            for family, pad, levels in (
                ("atlantis", PadCategory.PLATE, (None, None, PadWetness.DAMP)),
                (
                    "san_marino",
                    PadCategory.REUSABLE_WET,
                    (PadWetness.WET, PadWetness.WET, None),
                ),
                (
                    "stingray",
                    PadCategory.REUSABLE_WET,
                    (None, PadWetness.WET, None),
                ),
                (
                    "topaz",
                    PadCategory.REUSABLE_WET,
                    (None, PadWetness.MODERATE, None),
                ),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    self.assertIs(
                        parse_current_state(snapshot).detected_pad, pad
                    )
                    settings = parse_settings(snapshot)
                    self.assertEqual(
                        (
                            settings.disposable_pad_wetness,
                            settings.reusable_pad_wetness,
                            settings.pad_plate_wetness,
                        ),
                        levels,
                    )
                    if family == "topaz":
                        cap = parse_identity(snapshot).capabilities
                        self.assertTrue(cap.supports_mission_mode_selection)
                        self.assertTrue(cap.supports_mop_only)
                        self.assertTrue(cap.supports_mission_scrub)
                        self.assertTrue(cap.supports_mission_pad_wetness)
                        self.assertTrue(cap.supports_zone_based_pad_washing)
                        self.assertIsNone(cap.supports_pad_drying)
                        self.assertIs(settings.pad_drying_allowed, True)
                        self.assertIs(settings.pad_washing_allowed, True)
                        self.assertIs(settings.pause_on_dirty_pad, False)

    def test_installed_components_by_family(self):
        with ZipFile(APK) as apk:
            for family, bootloader, camera, model in (
                ("atlantis", None, False, False),
                ("lewis", "4.0", False, False),
                ("ruby", "4.1", True, True),
                ("san_marino", "4.2", False, False),
                ("sapphire", "4.1", True, True),
                ("soho", "4.3", False, False),
                ("stingray", "4.1", True, False),
                ("topaz", "4.1", True, True),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    versions = parse_software(snapshot).components
                    if family == "atlantis":
                        self.assertIsNone(versions)
                        continue
                    if versions is None:
                        self.fail(f"Missing component versions for {family}")
                    self.assertEqual(versions.mobility_bootloader, bootloader)
                    self.assertIs(versions.camera is not None, camera)
                    self.assertIs(versions.parcels is not None, model)
                    if model:
                        self.assertIn(
                            "machine-learning-parcel",
                            present(versions.parcels),
                        )
                    if family == "san_marino":
                        self.assertEqual(versions.bumper, "")
                    elif family == "soho":
                        self.assertTrue(
                            present(versions.bumper).startswith("2.0.1")
                        )
                    else:
                        self.assertIsNone(versions.bumper)

    def test_last_software_update(self):
        with ZipFile(APK) as apk:
            for family, expected in (
                ("atlantis", datetime(2020, 3, 6, 12, 32, 53, tzinfo=UTC)),
                ("lewis", datetime(2019, 9, 2, 15, 8, 39, tzinfo=UTC)),
                ("ruby", datetime(2022, 1, 14, 16, 56, 57, tzinfo=UTC)),
                ("san_marino", datetime(2019, 9, 3, 13, 0, 21, tzinfo=UTC)),
                ("sapphire", datetime(2022, 1, 14, 16, 56, 57, tzinfo=UTC)),
                ("soho", None),
                ("stingray", datetime(2021, 9, 2, 15, 18, 23, tzinfo=UTC)),
                ("topaz", datetime(2024, 7, 17, 14, 50, 54, tzinfo=UTC)),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    software = parse_software(snapshot)
                    self.assertEqual(software.last_updated_at, expected)
                    self.assertIs(
                        software.update_status, FirmwareUpdateStatus.IDLE
                    )
                    self.assertIs(
                        software.update_origin,
                        {
                            "atlantis": FirmwareUpdateOrigin.ON_DEMAND,
                            "lewis": FirmwareUpdateOrigin.OTHER,
                            "stingray": FirmwareUpdateOrigin.OTHER,
                        }.get(family),
                    )
                    self.assertIs(
                        software.update_user_initiated,
                        {
                            "atlantis": True,
                            "lewis": False,
                            "stingray": False,
                        }.get(family),
                    )

    def test_last_command_forms(self) -> None:
        with ZipFile(APK) as apk:
            for family, name in (
                ("atlantis", CommandName.START),
                ("lewis", CommandName.ADD_ROBOT_START),
                ("ruby", None),
                ("sapphire", None),
                ("stingray", None),
                ("soho", CommandName.USER_INTERFACE),
                ("topaz", CommandName.USER_INTERFACE),
                ("san_marino", CommandName.START),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    command = parse_software(snapshot).last_command
                    if name is None:
                        self.assertIsNone(command)
                        continue
                    if command is None:
                        self.fail(f"Missing {name} command for {family}")
                    self.assertIs(command.name, name)
                    if name is CommandName.USER_INTERFACE:
                        self.assertIs(
                            command.event, CommandEventType.USER_PREFERENCE
                        )
                        self.assertEqual(command.raw_event, "userPref")
                        self.assertIsNone(command.timestamp)
                    if family == "san_marino":
                        self.assertIsNone(present(command.targets)[0].kind)
                        self.assertIs(command.ordered, False)
                        self.assertEqual(
                            present(command.timestamp).timestamp(), 1568289586
                        )
                        self.assertEqual(command.initiator, "local_app")

    def test_favorite_commands(self):
        with ZipFile(APK) as apk:
            data = cast(
                "FavoritesData",
                json.loads(apk.read("res/raw/favorites_json_data.json")),
            )
        favorites = parse_favorites(data["favorites_data"])
        self.assertEqual(len(favorites), 6)
        self.assertEqual(
            [f.smart_clean for f in favorites], [True] * 3 + [False] * 3
        )
        self.assertTrue(
            all(f.commands[0].command_id == "1" for f in favorites)
        )
        self.assertEqual(favorites[3].color, "#AE72A3")
        self.assertEqual(sum(f.is_default for f in favorites), 3)
        self.assertEqual(
            [f.display_order for f in favorites], [0, 0, 0, 2, 0, 1]
        )
        self.assertTrue(
            all(f.cloud_capable and not f.hidden for f in favorites)
        )
        self.assertEqual(
            [len(f.commands[0].targets or ()) for f in favorites],
            [2, 2, 6, 0, 1, 0],
        )
        self.assertEqual(favorites[4].order, "series")
        self.assertIs(favorites[4].commands[0].select_all, False)
        self.assertTrue(favorites[5].commands[0].select_all)
        self.assertEqual(
            present(favorites[5].commands[0].parameters).operating_mode,
            OperatingMode.VACUUMING | OperatingMode.MOPPING,
        )
        targets = present(favorites[0].commands[0].targets)
        room = present(targets[0].parameters)
        self.assertIs(room.operating_mode, OperatingMode.VACUUMING)
        self.assertIs(room.disposable_pad_wetness, PadWetness.MODERATE)
        self.assertIsNone(room.scrub)
        self.assertIs(room.two_pass, False)

    def test_scheduled_room_names_in_android_maps(self):
        with ZipFile(APK) as apk:
            for family, indices in (
                ("lewis", [0, 1, 2]),
                ("ruby", [5, 1, 2, 6]),
                ("sapphire", [5, 1, 2, 6]),
                ("topaz", [5, 1, 2, 6]),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    tables = simulated_maps(apk, family)
                    rows = tables["AssetPersistentMapInfoTableCommand"][
                        "responseBody"
                    ]
                    maps = parse_smart_maps(rows, robot_id="unit")
                    schedule = parse_schedule(
                        snapshot,
                        robot_id="unit",
                        smart_maps=maps,
                    )
                    details = present(rows[0].get("active_pmapv_details"))
                    rooms = present(details.get("regions"))
                    names = [
                        target.name
                        for entry in present(schedule.entries)
                        for target in entry.command.targets or ()
                    ]
                    self.assertEqual(
                        names, [rooms[i]["name"] for i in indices]
                    )

    def test_schedule_preferences_and_team_links(self):
        with ZipFile(APK) as apk:
            for family in ("soho", "ruby", "sapphire", "topaz"):
                snapshot = simulated_shadow(apk, family)
                entries = present(parse_schedule(snapshot).entries)
                if family == "soho":
                    params = present(entries[0].command.parameters)
                    self.assertIs(params.vacuum_power, VacuumPower.NORMAL)
                    self.assertIs(params.passes, CleaningPasses.SINGLE)
                    self.assertTrue(params.carpet_boost)
                    self.assertIs(params.high_vacuum, False)
                    self.assertIs(params.careful_drive, False)
                else:
                    teams = {
                        entry.command.parameters.team_id
                        for entry in entries
                        if entry.command.parameters is not None
                    }
                    self.assertEqual(len(teams), 2)
                    self.assertNotIn(None, teams)

    def test_active_mission_matches_simulated_history_and_waits_for_publication(
        self,
    ):
        with ZipFile(APK) as apk:
            for family, history_family, expected in (
                ("ruby", "ruby", 108),
                ("sapphire", "sapphire", 108),
                ("san_marino", "san_marino", 35),
                ("lewis", "base", 234),
                ("topaz", "topaz", None),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    state = parse_current_state(snapshot, robot_id="unit")
                    self.assertIsNotNone(state.mission)
                    data = simulated_maps(apk, history_family)
                    history = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"],
                        robot_id="unit",
                    )
                    match = state.match_history(history)
                    lifetime = parse_robot_lifetime(snapshot)
                    self.assertEqual(
                        lifetime.cleaning_jobs,
                        124 if expected is None else expected,
                    )
                    self.assertEqual(
                        state.match_history([])
                        .reconcile(history)
                        .reconcile(history),
                        match,
                    )
                    if expected is None:
                        self.assertFalse(match.published)
                        self.assertEqual(match.matches, ())
                    else:
                        self.assertTrue(match.published)
                        self.assertFalse(match.ambiguous)
                        self.assertEqual(
                            present(match.mission).number, expected
                        )

    def test_named_target_resolution_matches_simulated_maps(self):
        with ZipFile(APK) as apk:
            base_data = simulated_maps(apk, "base")
            base_maps = parse_smart_maps(
                base_data["AssetPersistentMapInfoTableCommand"][
                    "responseBody"
                ],
                robot_id="unit",
            )
            self.assertIs(
                resolve_floor(base_maps, "First Floor", robot_id="unit"),
                base_maps[0],
            )
            for floor in ("First Floor", "Second Floor"):
                kitchen = resolve_room(
                    base_maps, "Kitchen", floor=floor, robot_id="unit"
                )
                self.assertEqual(kitchen.area_id, "6")
                self.assertEqual(kitchen.smart_map.name, floor)

            lewis_maps = parse_smart_maps(
                simulated_maps(apk, "lewis")[
                    "AssetPersistentMapInfoTableCommand"
                ]["responseBody"],
                robot_id="unit",
            )
            self.assertEqual(
                resolve_room(
                    lewis_maps, "Master Bedroom", robot_id="unit"
                ).area_id,
                "2",
            )
            self.assertEqual(
                resolve_zone(lewis_maps, "Desk", robot_id="unit").area_id,
                "0",
            )

            san_marino = parse_smart_maps(
                simulated_maps(apk, "san_marino")[
                    "AssetPersistentMapInfoTableCommand"
                ]["responseBody"],
                robot_id="unit",
            )
            third = resolve_floor(san_marino, "Third Floor", robot_id="unit")
            self.assertEqual(
                resolve_room(san_marino, "Hall", floor=third).area_id, "4"
            )
            self.assertEqual(
                resolve_zone(san_marino, "Desk", floor=third).area_id, "0"
            )

    def test_san_marino_runs_use_distinct_floors_for_the_same_room_id(
        self,
    ) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "san_marino")
        floors = parse_smart_maps(
            data["AssetPersistentMapInfoTableCommand"]["responseBody"],
            robot_id="unit",
        )
        jobs = parse_mission_history(
            data["GetMissionHistory"]["responseBody"], robot_id="unit"
        )
        self.assertGreater(
            present(floors[2].last_version_at),
            present(floors[0].last_version_at),
        )
        for job, floor in ((jobs[1], floors[0]), (jobs[2], floors[1])):
            self.assertEqual(present(job.command).map_id, floor.version.map_id)
            self.assertIn(floor.version, present(job.maps))
            # Replay each reported location as a San Marino 3.6.6 room event.
            timeline = parse_mission_timeline(
                {
                    "ver": "2.1.0",
                    "nMssn": job.number,
                    "event": [
                        {
                            "type": "room",
                            "room": {
                                "pmapId": floor.version.map_id,
                                "pmapvId": floor.version.version_id,
                                "rid": "7",
                            },
                        }
                    ],
                },
                robot_id="unit",
                smart_maps=floors,
            )
            self.assertEqual(timeline.active_map_versions, {floor.version})
            self.assertIsNone(present(timeline.active_target).name)

    def test_san_marino_timeline_room_names(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "san_marino")
        maps = parse_smart_maps(
            data["AssetPersistentMapInfoTableCommand"]["responseBody"],
            robot_id="unit",
        )
        floor = resolve_floor(maps, "Third Floor", robot_id="unit")
        version: MapVersionFields = {
            "pmapId": floor.version.map_id,
            "pmapvId": floor.version.version_id,
        }
        # San Marino v324, Classic's string reader and San Marino 3.6.6.
        cases: tuple[tuple[str, VisitFields], ...] = (
            ("2.0.0", {**version, "regionId": 4}),
            ("2.0.0", {**version, "regionId": "4"}),
            ("2.1.0", {**version, "rid": "4"}),
        )
        for schema, room in cases:
            timeline = parse_mission_timeline(
                {
                    "ver": schema,
                    "nMssn": 42,
                    "event": [{"type": "room", "ts": 100, "room": room}],
                },
                robot_id="unit",
                smart_maps=maps,
            )
            target = present(timeline.active_target)
            self.assertEqual(target.area_id, "4")
            self.assertEqual(target.name, "Hall")

    def test_timeline_documents_in_android_history(self) -> None:
        with ZipFile(APK) as apk:
            for family, count, visits, identified in (
                ("lewis", 36, 108, 13),
                ("ruby", 21, 62, 21),
                ("sapphire", 21, 62, 21),
                ("topaz", 21, 62, 21),
            ):
                with self.subTest(family=family):
                    timelines = cast(
                        "TimelineResponses",
                        json.loads(
                            apk.read(
                                f"res/raw/{family}_pmap_umf_responses.json"
                            )
                        ),
                    )
                    rows = timelines["GetMissionHistory"]["responseBody"]
                    self.assertEqual(len(rows), count)
                    total = 0
                    with_id = 0
                    for row in rows:
                        report = parse_mission_timeline(
                            row["timeline"], robot_id="unit"
                        )
                        original = row["cmd"]
                        if "favorite_id" in original:
                            command = present(report.command)
                            self.assertEqual(
                                command.favorite_id, original["favorite_id"]
                            )
                        self.assertEqual(report.number, row["nMssn"])
                        self.assertEqual(
                            report.mission_id, row.get("missionId")
                        )
                        if report.mission_id is not None:
                            with_id += 1
                        (current,) = present(report.current_events)
                        self.assertIs(current.kind, TimelineMarker.FINISH)
                        self.assertIsNotNone(report.command)
                        self.assertIsNone(report.active_command)
                        self.assertIsNone(report.future_events)
                        self.assertIsNone(report.area_plan)
                        total += len(present(report.visits))
                    self.assertEqual(total, visits)
                    self.assertEqual(with_id, identified)

    def test_inferred_furniture_and_flooring_on_android_maps(self):
        with ZipFile(APK) as apk:
            for family, count, links in (
                ("ruby", 10, 7),
                ("sapphire", 10, 7),
                ("topaz", 10, 7),
                ("lewis", 7, 1),
                ("san_marino", 1, 0),
            ):
                data = simulated_maps(apk, family)
                objects = linked = 0
                for doc in data["AssetPersistentMapUmfCommand"][
                    "responseBody"
                ]:
                    header = doc["maps"][0]["map_header"]
                    floor = parse_map_geometry(
                        doc,
                        robot_id="unit",
                        version=MapVersion(header["id"], header["version"]),
                    )
                    objects += len(floor.objects or {})
                    for zone in (floor.observed_zones or {}).values():
                        (related,) = present(zone.related_objects).values()
                        item = present(related)
                        extent = ZoneExtent(present(zone.extent))
                        self.assertIs(
                            item.object_type,
                            {
                                ZoneExtent.AROUND_BED: MapObjectType.BED,
                                ZoneExtent.AROUND_SOFA: MapObjectType.SOFA,
                                ZoneExtent.RUG: MapObjectType.CARPET,
                            }[extent],
                        )
                        self.assertEqual(item.room, floor.rooms[item.room_id])
                        linked += 1
                self.assertEqual((objects, linked), (count, links))

    def test_dock_and_mission_poses_on_android_maps(self):
        with ZipFile(APK) as apk:
            for family, dock_counts in (
                ("lewis", [1, 0]),
                ("san_marino", [1, 1, 0]),
                ("ruby", [1]),
                ("sapphire", [1]),
                ("topaz", [1]),
            ):
                data = simulated_maps(apk, family)
                documents = data["AssetPersistentMapUmfCommand"][
                    "responseBody"
                ]
                for doc, count in zip(documents, dock_counts, strict=True):
                    wire = doc["maps"][0]
                    header = wire["map_header"]
                    result = parse_map_geometry(
                        doc,
                        robot_id="unit",
                        version=MapVersion(header["id"], header["version"]),
                    )
                    table = {
                        pose["id"]: MapPose(
                            MapPoint(*pose["coordinates"]), pose["ori_rad"]
                        )
                        for pose in wire["poses2d"]
                    }
                    groups = present(wire.get("typed_poses"))
                    for group, poses, size in (
                        (groups.get("dock_poses"), result.dock_poses, count),
                        (groups.get("start_pose"), result.start_poses, 1),
                        (groups.get("end_pose"), result.end_poses, 1),
                    ):
                        geometry = present(group)["geometry"]
                        if geometry["type"] != "multipose":
                            self.fail("Expected a multipose group")
                        ids = geometry["ids"]
                        self.assertEqual(len(ids), size)
                        self.assertEqual(
                            poses, tuple(table[ident] for ident in ids)
                        )

    def test_sapphire_svg_keeps_reported_layers_and_event_poses(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "sapphire")
        (doc,) = data["AssetPersistentMapUmfCommand"]["responseBody"]
        header = doc["maps"][0]["map_header"]
        geometry = parse_map_geometry(
            doc,
            robot_id="unit",
            version=MapVersion(header["id"], header["version"]),
        )
        root = fromstring(export_map_svg(geometry))
        for name, count in (
            ("rooms", 8),
            ("doors", 7),
            ("coverage-points", 3258),
            ("clutter", 10),
            ("hazards", 3),
            ("ride-up", 47),
            ("escape-events", 40),
        ):
            self.assertEqual(
                len(present(root.find(f".//*[@id='{name}']"))), count
            )
        event = present(root.find(".//*[@id='escape-events']/{*}circle"))
        self.assertEqual(event.get("data-event"), "side_brush_stall_detected")
        self.assertEqual(event.get("cx"), "-0.1874")
        self.assertEqual(event.get("cy"), "-1.4453")
        self.assertEqual(event.get("data-heading"), "-0.4309")

    def test_mapped_events_across_classic_revisions(self):
        # Final count is the number of room matches from a winding-angle check.
        with ZipFile(APK) as apk:
            for family, expected in (
                ("ruby", [(3, 40, 47, 38)]),
                ("sapphire", [(3, 40, 47, 38)]),
                ("topaz", [(3, 40, 47, 38)]),
                ("lewis", [(None, 28, 55, 27), (None, 1, 0, 1)]),
                (
                    "san_marino",
                    [(None, 1, None, 0), (None, 2, None, 2), (None, 1, 0, 1)],
                ),
            ):
                data = simulated_maps(apk, family)
                actual: list[tuple[object, ...]] = []
                for doc in data["AssetPersistentMapUmfCommand"][
                    "responseBody"
                ]:
                    wire = doc["maps"][0]
                    header = wire["map_header"]
                    floor = parse_map_geometry(
                        doc,
                        robot_id="unit",
                        version=MapVersion(header["id"], header["version"]),
                    )
                    escape_events = present(floor.escape_events)
                    actual.append(
                        (
                            None
                            if floor.hazards is None
                            else len(floor.hazards),
                            len(escape_events),
                            None
                            if floor.ride_up_poses is None
                            else len(floor.ride_up_poses),
                            sum(
                                len(floor.rooms_at(event.pose.position))
                                for event in escape_events
                            ),
                        )
                    )
                    for hazard in floor.hazards or ():
                        self.assertEqual(len(hazard.polygon.outlines[0]), 4)
                    events = next(
                        layer
                        for layer in present(wire.get("layers"))
                        if layer["layer_type"] == "escape_events"
                    )
                    geometry = present(events.get("geometry"))
                    if geometry["type"] != "pose2dconcise_event":
                        self.fail("Expected an escape event layer")
                    for event, raw in zip(
                        escape_events,
                        geometry["list"],
                        strict=True,
                    ):
                        self.assertIsInstance(event.kind, EscapeEventType)
                        self.assertEqual(event.kind, raw["event"])
                        pose = event.pose
                        self.assertTrue(
                            [
                                pose.position.x,
                                pose.position.y,
                                pose.orientation_rad,
                            ]
                            == raw["pose"]
                        )
                self.assertEqual(actual, expected)

    def test_coverage_samples_polygons_and_frontiers_across_revisions(self):
        common = (3258, 0, 10, 16, 2)
        small = (894, 115, 12, 1, 0)
        with ZipFile(APK) as apk:
            for family, expected in (
                ("ruby", [common]),
                ("sapphire", [common]),
                ("topaz", [common]),
                ("lewis", [(1769, 185, 12, 6, 4), small]),
                (
                    "san_marino",
                    [(7086, 0, 34, None, None), (5698, 0, 15, 10, 1), small],
                ),
            ):
                data = simulated_maps(apk, family)
                docs = data["AssetPersistentMapUmfCommand"]["responseBody"]
                actual: list[tuple[object, ...]] = []
                for doc in docs:
                    header = doc["maps"][0]["map_header"]
                    floor = parse_map_geometry(
                        doc,
                        robot_id="unit",
                        version=MapVersion(header["id"], header["version"]),
                    )
                    rings = None
                    if floor.coverage is not None:
                        (report,) = floor.coverage
                        self.assertIsNone(report.mode)
                        (polygon,) = report.polygons
                        rings = len(polygon.outlines)
                    actual.append(
                        (
                            len(present(floor.coverage_points).points),
                            len(present(floor.dirt_points).points),
                            len(present(floor.clutter)),
                            rings,
                            None
                            if floor.frontiers is None
                            else len(floor.frontiers),
                        )
                    )
                self.assertEqual(actual, expected)

    def test_umf_header_joins_mission_layers_and_unfinished_areas(self):
        with ZipFile(APK) as apk:
            for family in (
                "lewis",
                "sapphire",
                "ruby",
                "topaz",
                "san_marino",
                "base",
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    missions = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"],
                        robot_id="unit",
                    )
                    for doc in data["AssetPersistentMapUmfCommand"][
                        "responseBody"
                    ]:
                        header = doc["maps"][0]["map_header"]
                        geometry = parse_map_geometry(
                            doc,
                            robot_id="unit",
                            version=MapVersion(
                                header["id"], header["version"]
                            ),
                        )
                        self.assertEqual(
                            geometry.created_at,
                            datetime.fromtimestamp(
                                present(header.get("create_time")), UTC
                            ),
                        )
                        referenced = [
                            item
                            for item in missions
                            if any(
                                version == geometry.version
                                for version in item.maps or ()
                            )
                        ]
                        if not referenced:
                            continue
                        matching = [
                            mission
                            for mission in missions
                            if mission.mission_id == header.get("mission_id")
                        ]
                        if "mission_id" in header:
                            self.assertEqual(len(matching), 1)
                            mission = matching[0]
                            self.assertEqual(
                                geometry.mission_id, mission.mission_id
                            )
                            self.assertEqual(
                                geometry.mission_number, mission.number
                            )
                            joined = join_mission_run(mission, geometry)
                            self.assertIs(
                                joined.association,
                                MissionMapAssociation.MATCHED,
                            )
                            self.assertEqual(joined.floor, geometry.floor)
                            self.assertEqual(joined.run, geometry.run_layers)
                            run = present(joined.run)
                            self.assertEqual(
                                run.dock_poses, geometry.dock_poses
                            )
                            self.assertEqual(
                                run.start_poses, geometry.start_poses
                            )
                            self.assertEqual(run.end_poses, geometry.end_poses)
                            if family == "lewis":
                                self.assertEqual(len(present(run.coverage)), 1)
                                self.assertEqual(
                                    len(present(run.dirt_points).points), 185
                                )
                                self.assertEqual(len(present(run.clutter)), 12)
                                self.assertEqual(
                                    len(present(run.dock_poses)), 1
                                )
                            elif family in ("ruby", "sapphire", "topaz"):
                                self.assertEqual(len(present(run.hazards)), 3)
                                self.assertEqual(
                                    len(present(run.escape_events)), 40
                                )
                                self.assertEqual(
                                    len(present(run.ride_up_poses)), 47
                                )
                            for other in referenced:
                                if other is mission:
                                    continue
                                self.assertEqual(
                                    join_mission_run(other, geometry).run,
                                    None,
                                )
                                self.assertIs(
                                    join_mission_run(
                                        other, geometry
                                    ).association,
                                    MissionMapAssociation.MISMATCHED,
                                )
                        else:
                            self.assertIsNone(geometry.mission_id)
                            self.assertIsNone(geometry.mission_number)
                            joined = join_mission_run(referenced[0], geometry)
                            self.assertIs(
                                joined.association,
                                MissionMapAssociation.UNIDENTIFIED,
                            )
                            self.assertIsNone(joined.run)
                            self.assertEqual(joined.floor, geometry.floor)
                            if family == "lewis":
                                unfinished = next(
                                    item
                                    for item in missions
                                    if item.number == 138
                                )
                                missed = join_mission_run(unfinished, geometry)
                                self.assertIs(
                                    missed.association,
                                    MissionMapAssociation.MISMATCHED,
                                )
                                (area,) = present(missed.missed_areas)
                                self.assertEqual(
                                    (area.kind, area.area_id, area.name),
                                    (AreaType.ROOM, "2", "Kitchen"),
                                )
                                self.assertIs(
                                    area.polygon, geometry.rooms["2"]
                                )

    def test_floor_types_preserve_layer_and_aggregate_geometry(self):
        with ZipFile(APK) as apk:
            for family, expected in (
                ("ruby", [(5, 36, 29)]),
                ("sapphire", [(5, 36, 29)]),
                ("topaz", [(5, 36, 29)]),
                ("lewis", [(6, 62, 62), None]),
                ("san_marino", [None, None, None]),
            ):
                data = simulated_maps(apk, family)
                docs = data["AssetPersistentMapUmfCommand"]["responseBody"]
                for doc, counts in zip(docs, expected, strict=True):
                    header = doc["maps"][0]["map_header"]
                    floor = parse_map_geometry(
                        doc,
                        robot_id="unit",
                        version=MapVersion(header["id"], header["version"]),
                    )
                    if counts is None:
                        self.assertIsNone(floor.floor_types)
                        self.assertIsNone(floor.aggregate_floor_types)
                        continue
                    (layer,) = present(floor.floor_types)
                    (aggregate,) = present(floor.aggregate_floor_types)
                    for surface, vertices in zip(
                        (layer, aggregate), counts[1:], strict=True
                    ):
                        self.assertIs(surface.floor_type, FloorType.CARPET)
                        self.assertEqual(len(surface.polygons), counts[0])
                        self.assertEqual(
                            sum(len(p.outlines[0]) for p in surface.polygons),
                            vertices,
                        )

    def test_versioned_geometry_on_android_spatial_maps(self):
        with ZipFile(APK) as apk:
            for family, counts in (
                ("lewis", [(4, 3, 3, 3), (6, 5, 2, 2)]),
                ("ruby", [(8, 7, 4, 2)]),
                ("sapphire", [(8, 7, 4, 2)]),
                ("topaz", [(8, 7, 4, 2)]),
                ("san_marino", [(5, 4, 0, 4), (8, 7, 0, 4), (6, 5, 2, 2)]),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    maps = parse_smart_maps(
                        data["AssetPersistentMapInfoTableCommand"][
                            "responseBody"
                        ],
                        robot_id="unit",
                    )
                    documents = data["AssetPersistentMapUmfCommand"][
                        "responseBody"
                    ]
                    actual: list[tuple[object, ...]] = []
                    for doc in documents:
                        wire = doc["maps"][0]
                        header = wire["map_header"]
                        version = MapVersion(header["id"], header["version"])
                        self.assertTrue(
                            any(m.version == version for m in maps)
                        )
                        result = parse_map_geometry(
                            doc, robot_id="unit", version=version
                        )
                        actual.append(
                            (
                                len(result.rooms),
                                len(present(result.doors)),
                                len(result.zones or {}),
                                len(present(result.keep_out_zones)),
                            )
                        )
                        points = {
                            p["id"]: tuple(p["coordinates"])
                            for p in wire["points2d"]
                        }
                        for room in wire["regions"]:
                            polygon = result.rooms[room["id"]]
                            for ids, outline in zip(
                                room["geometry"]["ids"],
                                polygon.outlines,
                                strict=True,
                            ):
                                self.assertTrue(
                                    [(p.x, p.y) for p in outline]
                                    == [points[i] for i in ids[:-1]]
                                )
                    self.assertEqual(actual, counts)

    def test_observed_zone_confidence_and_related_objects(self):
        rug = (ZoneExtent.RUG, 70)
        sofa = (ZoneExtent.AROUND_SOFA, 69)
        with ZipFile(APK) as apk:
            for family, expected in (
                ("lewis", [rug]),
                ("san_marino", []),
                ("ruby", [sofa, rug]),
                ("sapphire", [sofa, rug]),
                ("topaz", [sofa, rug]),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    rows = data["AssetPersistentMapInfoTableCommand"][
                        "responseBody"
                    ]
                    seen: list[tuple[object, object]] = []
                    for floor in parse_smart_maps(rows):
                        for zone in floor.observed_zones or ():
                            seen.append((zone.extent, zone.confidence))
                            self.assertEqual(
                                len(present(zone.related_object_ids)), 1
                            )
                            self.assertTrue(
                                zone.zone_id not in present(floor.zones)
                            )
                    self.assertEqual(seen, expected)

    def test_lewis_revision_clocks_and_room_candidates(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        floors = parse_smart_maps(
            data["AssetPersistentMapInfoTableCommand"]["responseBody"]
        )
        first, second = floors
        active = present(first.active_revision)
        self.assertIs(active.creator, MapCreator.ROBOT)
        self.assertIs(present(second.active_revision).creator, MapCreator.USER)
        self.assertEqual(
            first.created_at, datetime(2020, 7, 7, 17, 1, 6, tzinfo=UTC)
        )
        self.assertEqual(
            first.last_version_at,
            datetime(2022, 1, 27, 11, 32, 32, tzinfo=UTC),
        )
        self.assertEqual(
            active.created_at, datetime(2022, 1, 20, 10, 15, 7, tzinfo=UTC)
        )
        self.assertEqual(
            active.last_user_at, datetime(2022, 1, 18, 10, 10, 25, tzinfo=UTC)
        )
        self.assertEqual(first.user_orientation_rad, 0)
        first_map, second_map = data["AssetPersistentMapUmfCommand"][
            "responseBody"
        ]
        for doc, expected_name, category, score in (
            (first_map, "Kitchen", RoomType.DINING_ROOM, 0.42),
            (second_map, "Master Bedroom", RoomType.BEDROOM, 0.48),
        ):
            header = doc["maps"][0]["map_header"]
            geometry = parse_map_geometry(
                doc,
                robot_id="unit",
                version=MapVersion(header["id"], header["version"]),
            )
            options = present(geometry.room_suggestions)["2"]
            self.assertEqual(geometry.rooms["2"].name, expected_name)
            self.assertIs(options[0].room_type, category)
            self.assertEqual(options[0].score, score)
            self.assertEqual(options[-1].score, 0)

    def test_active_area_policies_on_android_maps(self):
        with ZipFile(APK) as apk:
            for family, rooms, zones in (
                ("lewis", 10, 5),
                ("ruby", 8, 4),
                ("sapphire", 8, 4),
                ("topaz", 8, 4),
                ("san_marino", 6, 2),
            ):
                with self.subTest(family=family):
                    body = simulated_maps(apk, family)
                    rows = body["AssetPersistentMapInfoTableCommand"][
                        "responseBody"
                    ]
                    floors = parse_smart_maps(rows, robot_id="unit")
                    room_policies = [
                        p
                        for f in floors
                        for p in (f.room_policies or {}).values()
                    ]
                    zone_policies = [
                        p
                        for f in floors
                        for p in (f.zone_policies or {}).values()
                    ]
                    self.assertEqual(len(room_policies), rooms)
                    self.assertEqual(len(zone_policies), zones)
                    for policy in room_policies + zone_policies:
                        self.assertIs(
                            policy.obstacle_avoidance,
                            AreaObstacleAvoidance.ALL_FEATURES,
                        )
                        self.assertEqual(policy.disabled_modes, 0)
                        self.assertEqual(policy.override_modes, 0)
                        self.assertTrue(policy.mopping_allowed)
                        self.assertTrue(policy.vacuuming_allowed)

    def test_smart_map_area_classifications(self):
        with ZipFile(APK) as apk:
            for family, index, room, category, extent in (
                ("base", 0, "8", "mud_room", None),
                ("lewis", 0, "2", "kitchen", ZoneExtent.AROUND_DINING_TABLE),
                (
                    "ruby",
                    0,
                    "1",
                    "living_room",
                    ZoneExtent.AROUND_DINING_TABLE,
                ),
                (
                    "san_marino",
                    2,
                    "2",
                    RoomType.UNKNOWN,
                    ZoneExtent.UNSPECIFIED,
                ),
                (
                    "sapphire",
                    0,
                    "1",
                    "living_room",
                    ZoneExtent.AROUND_DINING_TABLE,
                ),
                (
                    "topaz",
                    0,
                    "1",
                    "living_room",
                    ZoneExtent.AROUND_DINING_TABLE,
                ),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    rows = data["AssetPersistentMapInfoTableCommand"][
                        "responseBody"
                    ]
                    floor = parse_smart_maps(rows)[index]
                    self.assertEqual(present(floor.room_types)[room], category)
                    if extent is not None:
                        zone_details = present(floor.zone_details)
                        self.assertIs(
                            zone_details["0"].category,
                            ZoneType.FURNITURE,
                        )
                        self.assertIs(zone_details["0"].extent, extent)
                        self.assertEqual(
                            present(floor.keep_out_zone_types)["0"],
                            "unspecified",
                        )

    def test_robot_revisions_can_differ_from_the_visible_cloud_inventory(self):
        with ZipFile(APK) as apk:
            for family, count, matches in (
                ("lewis", 2, 2),
                ("ruby", 1, 1),
                ("sapphire", 1, 1),
                ("topaz", 1, 1),
                ("san_marino", 2, 0),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    tables = simulated_maps(apk, family)
                    state = parse_current_state(snapshot, robot_id="unit")
                    maps = parse_smart_maps(
                        tables["AssetPersistentMapInfoTableCommand"][
                            "responseBody"
                        ],
                        robot_id="unit",
                    )
                    self.assertEqual(len(present(state.map_versions)), count)
                    self.assertEqual(
                        sum(
                            state.has_map_version(m.version) is True
                            for m in maps
                        ),
                        matches,
                    )

    def test_map_copy_types_on_simulated_robots(self):
        with ZipFile(APK) as apk:

            def source(family: str) -> SmartMap:
                data = simulated_maps(apk, family)
                return parse_smart_maps(
                    data["AssetPersistentMapInfoTableCommand"]["responseBody"]
                )[0]

            lewis = source("lewis")
            ruby = source("ruby")
            self.assertEqual(lewis.shareability_type, 1)
            self.assertEqual(ruby.shareability_type, 4)
            for family, types in (
                ("ruby", (1, 4)),
                ("sapphire", (1, 4)),
                ("soho", (1, 2, 4, 6)),
                ("topaz", (1, 2, 4, 6, 8, 9)),
            ):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    state = parse_current_state(snapshot)
                    self.assertEqual(state.map_copy_types, types)
                    self.assertIs(state.supports_map_copy_type(lewis), True)
                    self.assertIs(state.supports_map_copy_type(ruby), True)
                    self.assertIsNone(state.supports_map_share_type(lewis))

    def test_map_estimates_by_active_version(self):
        def estimates(
            minutes: dict[str, int] | None,
        ) -> dict[str, MapEstimate] | None:
            if minutes is None:
                return None
            return {
                key: MapEstimate(value, EstimateConfidence.GOOD)
                for key, value in minutes.items()
            }

        upstairs: tuple[dict[str, int] | None, dict[str, int] | None] = (
            {"2": 13, "4": 3, "8": 9, "5": 10, "6": 4},
            {},
        )
        shared = (
            {"1": 17, "2": 2, "5": 6, "7": 11, "9": 10, "10": 5, "11": 3},
            {"3": 1},
        )
        with ZipFile(APK) as apk:
            cases: tuple[
                tuple[
                    str,
                    list[tuple[dict[str, int] | None, dict[str, int] | None]],
                ],
                ...,
            ] = (
                ("base", [({}, None), ({}, None)]),
                (
                    "lewis",
                    [
                        ({"2": 14, "8": 5, "9": 14, "7": 1}, {"0": 6, "1": 6}),
                        upstairs,
                    ],
                ),
                ("san_marino", [(None, None), (None, None), upstairs]),
                ("ruby", [shared]),
                ("sapphire", [shared]),
                ("topaz", [shared]),
            )
            for family, expected in cases:
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    rows = data["AssetPersistentMapInfoTableCommand"][
                        "responseBody"
                    ]
                    for floor, (rooms, zones) in zip(
                        parse_smart_maps(rows), expected, strict=True
                    ):
                        self.assertIsNone(floor.estimate)
                        self.assertEqual(
                            floor.room_estimates, estimates(rooms)
                        )
                        self.assertEqual(
                            floor.zone_estimates, estimates(zones)
                        )

    def test_lewis_travel_names_from_supplied_maps(self) -> None:
        with ZipFile(APK) as apk:
            data = simulated_maps(apk, "lewis")
        maps = parse_smart_maps(
            data["AssetPersistentMapInfoTableCommand"]["responseBody"],
            robot_id="unit",
        )
        missions = parse_mission_history(
            data["GetMissionHistory"]["responseBody"], robot_id="unit"
        )
        crossings: Counter[str | None] = Counter()
        destinations: Counter[str] = Counter()
        for mission in missions:
            detail = join_mission_details(mission, smart_maps=maps)
            crossings.update(c.name for c in present(detail.room_traversals))
            destinations.update(
                trip.name
                for interval in present(detail.intervals)
                if (trip := interval.travel) is not None
                and trip.name is not None
            )
        self.assertEqual(
            crossings, {"Living Room": 25, "Hall": 22, "Kitchen": 1}
        )
        self.assertEqual(
            destinations,
            {
                "Bathroom": 35,
                "Kitchen": 32,
                "Hall": 28,
                "Living Room": 4,
                "Dining Table": 2,
            },
        )

    def test_map_and_history_tables(self):
        with ZipFile(APK) as apk:
            for family, expected_maps, expected_history in (
                ("base", 2, 56),
                ("lewis", 2, 36),
                ("san_marino", 3, 20),
                ("ruby", 1, 21),
                ("sapphire", 1, 21),
                ("topaz", 1, 21),
            ):
                with self.subTest(family=family):
                    data = simulated_maps(apk, family)
                    maps = parse_smart_maps(
                        data["AssetPersistentMapInfoTableCommand"][
                            "responseBody"
                        ]
                    )
                    missions = parse_mission_history(
                        data["GetMissionHistory"]["responseBody"],
                        smart_maps=maps,
                    )
                    for index, floor in enumerate(maps):
                        sparse = family == "san_marino" and index < 2
                        self.assertEqual(floor.state, "active")
                        self.assertEqual(floor.merged_map_ids, ())
                        self.assertEqual(
                            floor.reported_learning_percent,
                            None if sparse else 100,
                        )
                        self.assertEqual(floor.adjusted_learning_percent, 100)
                        self.assertIs(floor.is_customized, not sparse)
                        self.assertIs(floor.is_ready_for_setup, sparse)
                    self.assertEqual(len(maps), expected_maps)
                    self.assertTrue(
                        all(m.started_on_dock is True for m in missions)
                    )
                    self.assertTrue(all(m.done_minutes == 0 for m in missions))
                    expected_flags = {
                        "base": 32,
                        "lewis": 32,
                        "san_marino": 1024,
                    }.get(family, 1056)
                    self.assertEqual(
                        {m.flags for m in missions},
                        {MissionFlag(expected_flags)},
                    )
                    self.assertEqual(len(missions), expected_history)
                    self.assertEqual(
                        sum(m.has_associated_map for m in missions),
                        19 if family == "san_marino" else expected_history,
                    )
                    self.assertTrue(all(m.robot_ids is None for m in maps))
                    if family == "san_marino":
                        self.assertEqual(sum(m.rooms is None for m in maps), 2)
                        self.assertEqual(
                            sum(present(m.tanks_used) for m in missions), 1
                        )
                        self.assertEqual(
                            [
                                m.number
                                for m in missions
                                if m.pass_overlap is PassOverlap.DETAIL_CLEAN
                            ],
                            [36, 35, 34, 33],
                        )
                        self.assertEqual(
                            sum(m.pass_overlap is None for m in missions), 16
                        )
                        pads = [m.detected_pad for m in missions]
                        self.assertEqual(
                            pads.count(PadCategory.DISPOSABLE_DRY), 11
                        )
                        self.assertEqual(
                            pads.count(PadCategory.REUSABLE_DRY), 6
                        )
                        self.assertEqual(
                            pads.count(PadCategory.DISPOSABLE_WET), 3
                        )
                        self.assertEqual(
                            sum(m.ended_on_dock is True for m in missions), 16
                        )
                    if family == "lewis":
                        self.assertEqual(
                            len({m.software_version for m in missions}), 5
                        )
                        self.assertTrue(
                            all(m.detected_pad is None for m in missions)
                        )
                        self.assertEqual(
                            sum(m.mission_id is not None for m in missions), 13
                        )
                        self.assertEqual(
                            sum(m.ended_on_dock is True for m in missions), 31
                        )
                        self.assertEqual(
                            sum(
                                m.initiator != present(m.command).initiator
                                for m in missions
                            ),
                            1,
                        )
                        targets = [
                            target
                            for m in missions
                            for target in (present(m.command).targets or ())
                        ]
                        self.assertEqual(
                            sum(t.kind is AreaType.ROOM for t in targets), 12
                        )
                        self.assertEqual(
                            sum(t.kind is AreaType.ZONE for t in targets), 1
                        )
                        self.assertEqual(
                            sum(len(m.room_visits or ()) for m in missions),
                            106,
                        )
                        crossings = [
                            c
                            for m in missions
                            for c in present(m.room_traversals)
                        ]
                        self.assertEqual(len(crossings), 48)
                        self.assertTrue(
                            all(
                                c.name is not None and c.trip is not None
                                for c in crossings
                            )
                        )
                        self.assertEqual(
                            sum(c.elapsed == timedelta() for c in crossings), 1
                        )
                        (crossing,) = present(missions[11].room_traversals)
                        self.assertEqual(
                            crossing.elapsed, timedelta(seconds=36)
                        )
                        trip = present(crossing.trip)
                        self.assertIs(
                            present(trip.travel).dock_reason,
                            DockReturnReason.USER_ENDED_MISSION,
                        )
                        self.assertEqual(missions[3].cleaning_minutes, 13)
                        self.assertEqual(missions[3].duration_minutes, 13)
                        self.assertEqual(
                            missions[3].net_visit_time, timedelta(seconds=549)
                        )
                        short, long = present(missions[3].zone_visits)
                        self.assertIs(short.status, VisitStatus.COMPLETE)
                        self.assertIs(long.status, VisitStatus.COMPLETE)
                        self.assertEqual(
                            missions[3].travel_time, timedelta(seconds=221)
                        )
                        first, second, home = (
                            i.travel
                            for i in present(missions[3].intervals)
                            if i.travel
                        )
                        for trip in (first, second):
                            self.assertIs(
                                trip.destination, TravelDestination.ZONE
                            )
                            self.assertEqual(trip.name, short.name)
                            self.assertEqual(trip.version, short.version)
                            self.assertEqual(trip.area_id, short.zone_id)
                            self.assertIsNone(trip.reason_code)
                        self.assertEqual(
                            (first.status_code, second.status_code), (1, 0)
                        )
                        self.assertIs(first.status_code, TravelStatus.FAILED)
                        self.assertIs(second.status_code, TravelStatus.ARRIVED)
                        self.assertIs(home.destination, TravelDestination.DOCK)
                        self.assertEqual(
                            (home.reason_code, home.status_code), (1, 0)
                        )
                        self.assertIs(
                            home.dock_reason, DockReturnReason.END_MISSION
                        )
                        self.assertEqual(short.travel_time, timedelta())
                        self.assertEqual(long.travel_time, timedelta())
                        self.assertEqual(short.elapsed, timedelta(seconds=148))
                        self.assertEqual(long.elapsed, timedelta(seconds=401))
                        self.assertIsNotNone(short.name)
                        self.assertIsNotNone(long.name)
                        # The 15-second evacuation is entirely inside a 23-second charge.
                        visit = present(missions[11].room_visits)[-1]
                        self.assertIs(visit.status, VisitStatus.ERROR)
                        room, dock = (
                            i.travel
                            for i in present(missions[11].intervals)
                            if i.travel
                        )
                        self.assertIs(room.destination, TravelDestination.ROOM)
                        self.assertEqual(room.area_id, visit.room_id)
                        self.assertEqual(dock.reason_code, 6)
                        self.assertIs(
                            dock.dock_reason,
                            DockReturnReason.USER_ENDED_MISSION,
                        )
                        self.assertIn(
                            dock, [i.travel for i in visit.interruptions]
                        )
                        self.assertEqual(
                            visit.travel_time, timedelta(seconds=59)
                        )
                        self.assertEqual(
                            missions[11].travel_time, timedelta(seconds=68)
                        )
                        self.assertEqual(visit.elapsed, timedelta(seconds=323))
                        self.assertEqual(
                            visit.net_elapsed, timedelta(seconds=239)
                        )
                        self.assertEqual(
                            missions[11].net_visit_time,
                            timedelta(seconds=1242),
                        )
                        charged = [
                            (
                                m.outcome,
                                m.cleaning_minutes,
                                m.charging_minutes,
                                m.duration_minutes,
                            )
                            for m in missions
                            if m.charging_minutes
                        ]
                        self.assertEqual(
                            charged,
                            [
                                (MissionOutcome.COMPLETED, 81, 19, 100),
                                (MissionOutcome.CANCELLED, 33, 720, 753),
                            ],
                        )
                        self.assertEqual(
                            sum(len(present(m.rooms)) for m in maps), 10
                        )
                        self.assertEqual(
                            sum(len(present(m.keep_out_zones)) for m in maps),
                            5,
                        )


@unittest.skipUnless(APK.is_file(), "Classic Android APK unavailable")
class AndroidRequests(unittest.IsolatedAsyncioTestCase):
    async def test_smart_clean_favorites_follow_requested_map_order(self):
        with ZipFile(APK) as apk:
            rows = cast(
                "FavoritesData",
                json.loads(apk.read("res/raw/favorites_json_data.json")),
            )["favorites_data"]
        selected = [rows[2], rows[0], rows[2], rows[1]]
        records: list[MapRecord] = []
        for row in selected:
            assert "smart_clean_data" in row
            records.append(
                cast("MapRecord", cast("object", row["smart_clean_data"]))
            )
        first = selected[0]
        assert "smart_clean" in first
        maps = parse_smart_maps(
            records, robot_id=first["smart_clean"]["robot_id"]
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.raw_path, b"/v1/user/favorites")
            return httpx2.Response(200, json=rows)

        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            recommendations = await Gateway(
                http, app_id="demo"
            ).smart_clean_recommendations(iter(maps))
        self.assertEqual(
            [f.favorite_id for f in recommendations],
            [row["favorite_id"] for row in selected],
        )

    async def test_android_smart_clean_favorites(self):
        with ZipFile(APK) as apk:
            rows = cast(
                "FavoritesData",
                json.loads(apk.read("res/raw/favorites_json_data.json")),
            )["favorites_data"]
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        for index, row in enumerate(rows[:3]):
            assert "commanddefs" in row and "smart_clean_data" in row
            source = row["commanddefs"][0]
            assert (
                "robot_id" in source
                and "regions" in source
                and "smart_clean_id" in source
            )
            data = row["smart_clean_data"]
            (robot,) = read_inventory(
                {
                    "robots": {
                        source["robot_id"]: {
                            "sku": "c710020",
                            "password": "dummy",
                            "cap": {
                                "maps": 3,
                                "pmaps": 9,
                                "oMode": 6,
                                "multiPass": 2,
                            },
                        }
                    }
                }
            ).robots
            maps = parse_smart_maps(
                [
                    {
                        "pmap_id": data["pmap_id"],
                        "active_pmapv_id": data["active_pmapv_id"],
                        "user_pmapv_id": data["user_pmapv_id"],
                        "active_pmapv_details": {
                            "regions": [
                                {"id": r["region_id"], "name": "Room"}
                                for r in source["regions"]
                            ]
                        },
                    }
                ],
                robot_id=robot.robot_id,
            )
            (favorite,) = parse_favorites([row], smart_maps=maps)
            details = present(favorite.smart_clean_data)
            self.assertEqual(details.smart_clean_id, source["smart_clean_id"])
            self.assertEqual(
                details.updated_at,
                datetime.fromtimestamp(data["updated_ts"], UTC),
            )
            self.assertEqual(
                details.active_map_version_id != details.user_map_version_id,
                index == 1,
            )
            self.assertEqual(details.last_mission_number is None, index == 2)
            self.assertTrue(
                all(
                    t.name == "Room"
                    for t in present(favorite.commands[0].targets)
                )
            )
            # CommandDefParams reads swScrub, absent in these recommendations.
            rooms = (
                ("4", "3"),
                ("1", "10"),
                ("11", "17", "18", "19", "13", "14"),
            )
            expected: list[dict[str, object]] = []
            for room_id in rooms[index]:
                region: dict[str, object] = {
                    "type": "rid",
                    "region_id": room_id,
                }
                if index < 2:
                    region["params"] = {
                        "operatingMode": 2,
                        "padWetness": {"disposable": 2, "reusable": 2},
                        "twoPass": False,
                        "noAutoPasses": True,
                    }
                expected.append(region)
            await controls.start_favorite(robot, favorite, smart_maps=maps)
            body = publisher.last_command
            self.assertIsInstance(body.pop("time"), int)
            self.assertEqual(
                body,
                {
                    "command": "start",
                    "initiator": "rmtApp",
                    "smart_clean_id": data["smart_clean_id"],
                    "favorite_id": row["favorite_id"],
                    "pmap_id": data["pmap_id"],
                    "user_pmapv_id": "",
                    "ordered": 1,
                    "regions": expected,
                },
            )
        self.assertEqual(publisher.publish.await_count, 3)

    async def test_android_regular_favorite_starts(self):
        with ZipFile(APK) as apk:
            rows = cast(
                "FavoritesData",
                json.loads(apk.read("res/raw/favorites_json_data.json")),
            )["favorites_data"]
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        (robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "c710020",
                        "password": "dummy",
                        "cap": {"maps": 3, "pmaps": 9, "oMode": 6},
                    }
                }
            }
        ).robots
        for index in (3, 4, 5):
            row = rows[index]
            assert "commanddefs" in row
            source = row["commanddefs"][0]
            source["robot_id"] = "unit"
            (favorite,) = parse_favorites([row])
            maps = []
            assert "select_all" in source
            if not source["select_all"]:
                assert (
                    "pmap_id" in source
                    and "user_pmapv_id" in source
                    and "regions" in source
                )
                maps = parse_smart_maps(
                    [
                        {
                            "pmap_id": source["pmap_id"],
                            "active_pmapv_id": "active",
                            "user_pmapv_id": source["user_pmapv_id"],
                            "active_pmapv_details": {
                                "regions": [
                                    {
                                        "id": source["regions"][0][
                                            "region_id"
                                        ],
                                        "name": "Room",
                                    }
                                ]
                            },
                        }
                    ],
                    robot_id="unit",
                )
            await controls.start_favorite(robot, favorite, smart_maps=maps)
            body = publisher.last_command
            self.assertIsInstance(body.pop("time"), int)
            self.assertEqual(body.pop("initiator"), "rmtApp")
            self.assertEqual(body.pop("favorite_id"), row["favorite_id"])
            self.assertEqual(
                body,
                {
                    k: v
                    for k, v in source.items()
                    if k not in ("id", "robot_id", "select_all")
                },
            )

    async def test_configured_cleaning_time_estimates(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            data = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        route = next(
            c
            for c in config["commandList"]
            if c["commandId"] == "GetTimeEstimates"
        )
        payload = cast(
            "TimeEstimateReport", data["GetTimeEstimates"]["responseBody"]
        )
        payload["robot_id"] = "unit"

        def respond(request: httpx2.Request) -> httpx2.Response:
            assert "httpMethod" in route and "urlPath" in route
            self.assertEqual(request.method, route["httpMethod"])
            self.assertEqual(
                request.url.raw_path, (route["urlPath"] % "unit").encode()
            )
            return httpx2.Response(200, json=payload)

        (robot,) = read_inventory(
            {"robots": {"unit": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            estimates = await Gateway(http, app_id="demo").time_estimates(
                robot
            )
        self.assertEqual(
            [e.minutes for e in estimates], [84, 135, 18, 34, 21, 5]
        )
        home, floor, first, second, other, zone = estimates
        self.assertIsNone(home.map_id)
        self.assertEqual(floor.map_id, first.map_id)
        self.assertIsNone(floor.area_id)
        self.assertEqual(first.area_id, second.area_id)
        self.assertNotEqual(first.area_id, other.area_id)
        self.assertIs(first.area_type, AreaType.ROOM)
        self.assertIs(zone.area_type, AreaType.ZONE)
        self.assertIs(first.confidence, EstimateConfidence.PARTIAL)
        self.assertIs(zone.confidence, EstimateConfidence.GOOD)
        parameters = present(first.parameters)
        self.assertIs(parameters.two_pass, True)
        self.assertIs(parameters.ignore_keep_out_zones, False)
        self.assertIsNone(present(second.parameters).ignore_keep_out_zones)

        # Construct an active run using the two parameter variants in the APK.
        assert "pmaps" in payload
        floor_data = payload["pmaps"][0]
        assert "regions" in floor_data
        room_id = floor_data["regions"][0]["region_id"]
        params: CommandParameters = {"twoPass": True}
        command: CommandPayload = {
            "command": "start",
            "pmap_id": floor_data["pmap_id"],
            "regions": [
                {"type": "rid", "region_id": room_id, "params": params}
            ],
        }
        report: TimelineReport = {
            "ver": "2.12.3",
            "nMssn": 1,
            "cmd": command,
            "event": [
                {
                    "type": "room",
                    "ts": 100,
                    "room": {
                        "rid": room_id,
                        "pmapId": floor_data["pmap_id"],
                        "pmapvId": "v",
                    },
                }
            ],
            "finEvents": [],
        }
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "single",
                    "commanddefs": [{**command, "robot_id": "unit"}],
                }
            ]
        )
        self.assertEqual(favorite.estimated_minutes(estimates), 34)
        schedule = parse_schedule(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "enabled": True,
                                "type": 0,
                                "start": {"day": [1], "hour": 8, "min": 0},
                                "cmd": {
                                    "command": "start",
                                    "pmap_id": floor_data["pmap_id"],
                                },
                            }
                        ]
                    }
                },
            },
            robot_id="unit",
        )
        (entry,) = present(schedule.entries)
        self.assertEqual(entry.estimated_minutes(estimates), 135)
        at = datetime.fromtimestamp(280, UTC)
        timeline = parse_mission_timeline(report, robot_id="unit")
        self.assertEqual(
            timeline.remaining_cleaning_minutes(estimates, at=at), 31
        )
        # Lewis 132 charge and evacuation relative to the room start.
        # Classic deducts both from 323 seconds, leaving 285 whole seconds.
        interrupted = parse_mission_timeline(
            {
                **report,
                "finEvents": [
                    {"type": "charge", "ts": 400, "ets": 423},
                    {"type": "evac", "ts": 401, "ets": 416},
                ],
            },
            robot_id="unit",
        )
        self.assertEqual(
            interrupted.remaining_cleaning_minutes(
                estimates, at=datetime.fromtimestamp(423, UTC)
            ),
            30,
        )
        params["noKOZ"] = 0
        timeline = parse_mission_timeline(report, robot_id="unit")
        self.assertEqual(
            timeline.remaining_cleaning_minutes(estimates, at=at), 15
        )

        # Classic matches the first upcoming area by map, type and ID.
        command["user_pmapv_id"] = "edited"
        command["regions"] = [
            {"type": "rid", "region_id": room_id, "params": params},
            {"type": "rid", "region_id": room_id, "params": {"twoPass": True}},
        ]
        repeated = parse_mission_timeline(report, robot_id="unit")
        self.assertEqual(
            repeated.remaining_cleaning_minutes(estimates, at=at), 18
        )

    async def test_lewis_geometry_names_visits_across_missions(self) -> None:
        with ZipFile(APK) as apk:
            robot = simulated_robot(simulated_shadow(apk, "lewis"))
            data = simulated_maps(apk, "lewis")
        rows = data["GetMissionHistory"]["responseBody"]
        room_run, zone_run = parse_mission_history(
            [row for row in rows if row["nMssn"] in (142, 141)],
            robot_id=robot.robot_id,
        )
        document = data["AssetPersistentMapUmfCommand"]["responseBody"][0]
        header = document["maps"][0]["map_header"]
        version = MapVersion(header["id"], header["version"])
        geometry = parse_map_geometry(
            document, robot_id=robot.robot_id, version=version
        )
        maps = {version: geometry}
        client = Gateway(None, app_id="demo")
        rooms = await client.mission_detail(robot, room_run, geometries=maps)
        zones = await client.mission_detail(robot, zone_run, geometries=maps)
        self.assertEqual(
            [visit.name for visit in present(rooms.room_visits)],
            ["Kitchen", "Living Room"],
        )
        self.assertEqual(
            [visit.name for visit in present(zones.zone_visits)],
            ["Dining Table", "Dining Table"],
        )

    async def test_configured_history_matches_bundled_gateway_template(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
        command = next(
            c
            for c in config["commandList"]
            if c["commandId"] == "GetMissionHistory"
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            assert "httpMethod" in command and "urlPath" in command
            self.assertEqual(request.method, command["httpMethod"])
            expected = command["urlPath"] % "unit" + "&app_id=demo%2Finstall"
            self.assertEqual(request.url.raw_path, expected.encode())
            return httpx2.Response(200, json=[])

        (robot,) = read_inventory(
            {"robots": {"unit": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            await Gateway(http, app_id="demo/install").mission_history(
                robot, limit="app_default"
            )

    async def test_combo_settings_match_android_routes(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
        commands = {c["commandId"]: c for c in config["commandList"]}
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        (device,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "Y051020",
                        "password": "dummy",
                        "cap": {"ns": 1, "suctionLvl": 1, "ppWetLvl": 1},
                    }
                }
            }
        ).robots
        await controls.update_settings(
            device, suction_level=SuctionLevel.TURBO
        )
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {"reported": {"padWetness": {"padPlate": 1}}},
            },
            robot_id="unit",
        )
        await controls.set_pad_wetness(device, settings, PadWetness.WET)
        expected = (
            (
                ("SetSuctionLevel", "SetSuctionLevelCommand,Set"),
                {"suctionLevel": 4},
            ),
            (
                (
                    "SetRobotPadPlateWetness",
                    "SetRobotPadPlateWetnessCommand,Set",
                ),
                {"padWetness": {"padPlate": 3}},
            ),
        )
        for call, (names, desired) in zip(
            publisher.calls, expected, strict=True
        ):
            topic, payload = call.args
            for name in names:
                route = commands[name]
                assert "networkList" in route and "namedShadow" in route
                self.assertIn("awsIot", route["networkList"])
                assert "write" in route
                self.assertTrue(route["write"])
                self.assertEqual(
                    topic,
                    f"$aws/things/unit/shadow/name/{route['namedShadow']}/update",
                )
            self.assertEqual(
                json.loads(payload), {"state": {"desired": desired}}
            )

    async def test_map_preferences_match_android_command_table(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
        routes = {c["commandId"]: c for c in config["commandList"]}
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        (device,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {
                            "maps": 3,
                            "pmaps": 5,
                            "ns": 1,
                            "wDevLoc": 2,
                            "odoa": 2,
                            "tileScan": 1,
                            "bleDevLoc": 1,
                        },
                    }
                }
            }
        ).robots
        avoidance = routes["ODOAMode"]
        assert "networkList" in avoidance and "namedShadow" in avoidance
        self.assertIn("awsIot", avoidance["networkList"])
        await controls.update_settings(
            device, obstacle_avoidance=ObstacleAvoidance.AUTOMATIC
        )
        self.assertEqual(
            publisher.last.args[0],
            f"$aws/things/unit/shadow/name/{avoidance['namedShadow']}/update",
        )
        for command, changes in (
            ("TileScanModeAllowed", RobotPreferences(tile_scan_allowed=True)),
            (
                "SetMapUploadAllowedCommand,Set",
                RobotPreferences(map_upload_allowed=True),
            ),
            (
                "PMapLearningAllowed",
                RobotPreferences(map_learning_allowed=True),
            ),
            (
                "PMapContinuousLearningAllowed",
                RobotPreferences(continuous_learning_allowed=True),
            ),
            (
                "WifiDeviceLocalizationAllowed",
                RobotPreferences(wifi_device_localization_allowed=True),
            ),
            (
                "BleDeviceLocalizationAllowed",
                RobotPreferences(ble_device_localization_allowed=True),
            ),
        ):
            route = routes[command]
            assert "write" in route
            self.assertTrue(route["write"])
            assert "networkList" in route and "namedShadow" in route
            self.assertIn("awsIot", route["networkList"])
            await controls.update_settings(device, **changes)
            self.assertEqual(
                publisher.last.args[0],
                f"$aws/things/unit/shadow/name/{route['namedShadow']}/update",
            )

    async def test_charging_light_route_matches_the_classic_command_table(
        self,
    ):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
        routes = {c["commandId"]: c for c in config["commandList"]}
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        (device,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "s950020",
                        "password": "dummy",
                        "cap": {"ns": 1},
                    }
                }
            }
        ).robots
        route = routes["SetChargingLightRightPattern"]
        assert "networkList" in route and "namedShadow" in route
        self.assertIn("awsIot", route["networkList"])
        assert "write" in route
        self.assertTrue(route["write"])
        settings = parse_settings(
            {
                "timestamp": 1,
                "state": {"reported": {"chrgLrPtrn": 0}},
            },
            robot_id="unit",
        )
        await controls.set_light(
            device, settings, ChargingLightPattern.DOCKING_ONLY
        )
        topic, payload = publisher.last.args
        self.assertEqual(
            topic,
            f"$aws/things/unit/shadow/name/{route['namedShadow']}/update",
        )
        self.assertEqual(
            json.loads(payload)["state"]["desired"], {"chrgLrPtrn": 1}
        )

    async def test_child_lock_from_android_reports_and_command_route(self):
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            route = next(
                c
                for c in config["commandList"]
                if c["commandId"] == "SetChildLock"
            )
            assert "write" in route
            self.assertTrue(route["write"])
            assert "networkList" in route and "namedShadow" in route
            self.assertIn("awsIot", route["networkList"])
            for family in ("soho", "topaz"):
                with self.subTest(family=family):
                    snapshot = simulated_shadow(apk, family)
                    settings = parse_settings(snapshot, robot_id="unit")
                    self.assertIs(settings.child_lock, False)
                    device = simulated_robot(snapshot)
                    await controls.set_child_lock(
                        device, settings, enabled=True
                    )
                    topic, _ = publisher.last.args
                    self.assertEqual(
                        topic,
                        f"$aws/things/unit/shadow/name/{route['namedShadow']}/update",
                    )
                    desired = publisher.last_shadow_update
                    assert "childLock" in desired
                    self.assertIs(desired["childLock"], True)

    async def test_registration_matches_android_config_and_simulator(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            responses = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        key = "GetSerialNumberData"
        route = next(c for c in config["commandList"] if c["commandId"] == key)
        body = cast("RegistrationRecord", responses[key]["responseBody"])
        owner = body["RobotID"]

        def respond(request: httpx2.Request) -> httpx2.Response:
            assert "httpMethod" in route and "urlPath" in route
            self.assertEqual(request.method, route["httpMethod"])
            self.assertTrue(
                request.url.raw_path == (route["urlPath"] % owner).encode()
            )
            return httpx2.Response(200, json=body)

        (robot,) = read_inventory(
            {"robots": {owner: {"sku": body["sku"], "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            record = await Gateway(http, app_id="demo").robot_registration(
                robot
            )
        self.assertTrue(record.robot_id == owner)
        self.assertTrue(record.serial_number == body["SerialNumber"])
        self.assertIsNone(record.built_as_sku)
        self.assertIsNone(record.family)
        self.assertEqual(record.sku, body["sku"])
        self.assertIsNone(record.first_registered_at)
        self.assertIs(record.is_refurbished, False)
        self.assertIs(record.is_raas, False)
        self.assertIs(record.is_smartcare, False)
        (entry,) = record.serial_history
        self.assertTrue(entry.serial_number == record.serial_number)
        self.assertEqual(entry.effective_from.timestamp(), 1604224469)

    async def test_notification_window_matches_android_config_and_simulator(
        self,
    ):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            responses = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        route = next(
            c
            for c in config["commandList"]
            if c["commandId"] == "GetNotifications"
        )
        body = cast(
            "NotificationResponse",
            responses["GetNotifications"]["responseBody"],
        )
        owner = body["events"][0]["robot_id"]

        def respond(request: httpx2.Request) -> httpx2.Response:
            assert "httpMethod" in route and "urlPath" in route
            self.assertEqual(request.method, route["httpMethod"])
            self.assertEqual(
                request.url.raw_path,
                (route["urlPath"] % (owner, "7.18.0")).encode(),
            )
            return httpx2.Response(200, json=body)

        (robot,) = read_inventory(
            {"robots": {owner: {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            items = await Gateway(
                http, app_id="demo", app_version="7.18.0"
            ).notifications(robot)
        self.assertEqual(len(items), 15)
        self.assertIs(items[0].action_type, NotificationAction.CONTENT)
        self.assertIs(items[3].action_type, NotificationAction.WEB_VIEW)
        self.assertIs(
            items[4].action_type, NotificationAction.SCRIPTED_NAVIGATION
        )
        self.assertEqual(len({n.event_id for n in items}), 15)
        self.assertEqual(len({n.object_id for n in items}), 7)
        references = [ref for item in items for ref in item.surveys]
        self.assertEqual(len({ref.survey_id for ref in references}), 2)
        self.assertEqual(
            [ref.event_id for ref in references], [n.event_id for n in items]
        )
        self.assertTrue(
            all(n.state is NotificationState.UNREAD for n in items)
        )
        self.assertEqual(
            items[0].starts_at, datetime(2019, 8, 20, 22, 2, 26, tzinfo=UTC)
        )
        self.assertEqual(
            items[0].ends_at, datetime(2019, 9, 3, 22, 2, 26, tzinfo=UTC)
        )
        self.assertEqual(items[0].category, "Tips")
        self.assertEqual(sum(n.headline is not None for n in items), 13)
        self.assertEqual(sum(n.headline_id is not None for n in items), 11)
        self.assertIsNotNone(items[1].content[0].html_id)
        self.assertIsNotNone(items[3].content[0].webview_url)
        self.assertIs(items[-1].kind, NotificationKind.SCHEDULE_RECOMMENDATION)
        self.assertEqual(
            [block.display_order for block in items[-1].content], [0, 1]
        )

        schedule = present(items[-1].schedule_recommendation)
        self.assertEqual(schedule.version, "1.0")
        self.assertEqual(schedule.timezone, "America/New_York")
        self.assertEqual(
            [
                (s.day, s.local_time, s.score, s.room_id)
                for s in schedule.suggestions
            ],
            [
                (Day.WEDNESDAY, time(19, 30), 5, None),
                (Day.THURSDAY, time(2, 30), 4, None),
            ],
        )

    async def test_team_status_reads_the_simulated_partner_shadow(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            responses = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        key = "GetNonCurrentRobotThingShadow"
        command = next(
            c for c in config["commandList"] if c["commandId"] == key
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            assert "httpMethod" in command and "urlPath" in command
            self.assertEqual(request.method, command["httpMethod"])
            self.assertEqual(
                request.url.raw_path, (command["urlPath"] % "vac").encode()
            )
            return httpx2.Response(200, json=responses[key]["responseBody"])

        (robot,) = read_inventory(
            {"robots": {"vac": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            shadow = await Gateway(http, app_id="demo").teaming_shadow(robot)
        self.assertEqual(shadow.robot_id, "vac")
        self.assertEqual(shadow.current_state.version, 56090)
        self.assertEqual(shadow.current_state.battery_percent, 100)
        mission = present(shadow.current_state.mission)
        self.assertEqual(mission.number, 231)
        self.assertIs(mission.ready_as_team_primary, True)
        self.assertIs(shadow.connectivity.connected, True)
        self.assertEqual(shadow.lifetime.runtime_minutes, 8714)
        self.assertEqual(shadow.settings.pass_overlap, 15)

    async def test_teaming_gateway_and_one_time_response(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            responses = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        commands = {c["commandId"]: c for c in config["commandList"]}
        pending = iter(
            (
                "GetTeamingConfig",
                "GetTeamingReport",
                "EnableTeamingConfig",
                "CancelTeamingConfig",
                "DeleteTeamingConfig",
            )
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            command = commands[next(pending)]
            assert "httpMethod" in command and "urlPath" in command
            self.assertEqual(request.method, command["httpMethod"])
            self.assertEqual(
                request.url.raw_path, (command["urlPath"] % "unit").encode()
            )
            if command["commandId"] == "GetTeamingReport":
                # The simulator supplies the report route but no report body.
                return httpx2.Response(200, json={"report": []})
            return httpx2.Response(
                200, json=responses["GetTeamingConfig"]["responseBody"]
            )

        (robot, partner) = read_inventory(
            {
                "robots": {
                    "unit": {"sku": "i710020", "password": "dummy"},
                    "unit2": {"sku": "m610020", "password": "dummy"},
                }
            }
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="demo")
            self.assertEqual(await client.teaming_configurations(robot), [])
            self.assertEqual(await client.teaming_reports(robot), [])
            await client.set_recurring_teaming_enabled(
                robot, partner, enabled=False
            )
            (synthetic,) = parse_teaming_configurations(
                {
                    "teaming": {
                        "primary": [
                            {
                                "teaming_type": "onetime",
                                "secondary_robot_id": "unit2",
                                "onetime_data": {
                                    "team_id": "example",
                                    "cmd": {"command": "start"},
                                },
                            }
                        ]
                    }
                },
                robot_id="unit",
            )
            await client.cancel_teaming(robot, partner, synthetic)
            await client.delete_teaming(
                robot, partner, kind=TeamingType.ONE_TIME
            )
        (team,) = parse_teaming_configurations(
            cast(
                "TeamConfigurationResponse",
                responses["SendTeamingConfig"]["responseBody"],
            ),
            robot_id="unit",
        )
        self.assertIs(team.kind, TeamingType.ONE_TIME)
        self.assertEqual(team.primary_robot_id, "unit")
        self.assertTrue(team.ignore_primary_failure)
        self.assertEqual(team.secondary_command.name, "start")

    async def test_one_time_team_routes_and_configuration_shape(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
            responses = cast(
                "dict[str, Response[object]]",
                json.loads(apk.read("res/raw/base_apigw_sim_responses.json")),
            )
        commands = {c["commandId"]: c for c in config["commandList"]}
        pending = iter(
            (
                "GetTeamingConfig",
                "SendTeamingConfig",
                "SendNonCurrentRobotMissionCommand",
            )
        )

        def respond(request: httpx2.Request) -> httpx2.Response:
            name = next(pending)
            route = commands[name]
            assert "httpMethod" in route and "urlPath" in route
            self.assertEqual(request.method, route["httpMethod"])
            self.assertEqual(request.url.path, route["urlPath"] % "vac")
            if name == "SendNonCurrentRobotMissionCommand":
                return httpx2.Response(204)
            body = cast(
                "TeamConfigurationResponse", responses[name]["responseBody"]
            )
            if name == "SendTeamingConfig":
                teams = body["teaming"]
                assert "primary" in teams
                (example,) = teams["primary"]
                assert (
                    "onetime_data" in example
                    and "team_id" in example["onetime_data"]
                )
                payload = cast(
                    "dict[str, object]", json.loads(request.content)
                )
                action = cast("TeamAction", payload["teaming_data"])
                assert "team_id" in action
                example["secondary_robot_id"] = "mop"
                team_id = action["team_id"]
                self.assertEqual(
                    len(team_id), len(example["onetime_data"]["team_id"])
                )
                example["onetime_data"]["team_id"] = team_id
                self.assertEqual(
                    payload["teaming_data"], example["onetime_data"]
                )
            return httpx2.Response(200, json=body)

        mop, vac = read_inventory(
            {
                "robots": {
                    "vac": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                    "mop": {
                        "sku": "m610020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                }
            }
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="demo")
            await client.start_teaming(
                Cleaning(robot=vac),
                Cleaning(robot=mop),
                ignore_primary_failure=True,
            )
        self.assertIsNone(next(pending, None))

    async def test_part_reset_matches_configured_robot_endpoint(self):
        with ZipFile(APK) as apk:
            config = cast(
                "CommandConfig",
                json.loads(apk.read("res/raw/base_roomba_config.json")),
            )
        commands = {c["commandId"]: c for c in config["commandList"]}

        def respond(request: httpx2.Request) -> httpx2.Response:
            command = commands[
                "ResetRobotParts" if request.content else "GetRobotParts"
            ]
            assert "httpMethod" in command and "urlPath" in command
            self.assertEqual(request.method, command["httpMethod"])
            self.assertEqual(request.url.path, command["urlPath"] % "unit")
            if request.content:
                return httpx2.Response(200, json={})
            return httpx2.Response(
                200,
                json={
                    "parts": [
                        {
                            "part_id": "filter",
                            "counter": 90,
                            "count_type": "minutes",
                            "reset_by": "user",
                        }
                    ]
                },
            )

        (robot,) = read_inventory(
            {"robots": {"unit": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            client = Gateway(http, app_id="demo")
            (part,) = await client.part_life(robot)
            await client.reset_part(robot, part)

    @staticmethod
    def simulator(apk: ZipFile, family: str):
        data = simulated_maps(apk, family)
        floor = parse_smart_maps(
            data["AssetPersistentMapInfoTableCommand"]["responseBody"],
            robot_id="unit",
        )[0]
        snapshot = simulated_shadow(apk, family)
        reported = snapshot["state"]["reported"]
        robot = simulated_robot(snapshot)
        return robot, floor, data, reported

    async def test_zone_from_map_matches_simulator_mission(self):
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        with ZipFile(APK) as apk:
            for family, index in (
                ("lewis", 0),
                ("ruby", 3),
                ("sapphire", 3),
                ("topaz", 3),
            ):
                with self.subTest(family=family):
                    robot, floor, data, _ = self.simulator(apk, family)
                    target = AreaTarget(
                        list(present(floor.zones))[index], AreaType.ZONE
                    )
                    await controls.clean_areas(
                        robot, floor, [target], ordered=True
                    )
                    actual = publisher.last_command
                    expected = next(
                        row["cmd"]
                        for row in data["GetMissionHistory"]["responseBody"]
                        if "cmd" in row
                        and any(
                            r.get("type") == "zid"
                            for r in row["cmd"].get("regions", [])
                        )
                    )
                    # The simulator issued a local command at a different time.
                    for key in (
                        "command",
                        "regions",
                        "ordered",
                        "pmap_id",
                        "user_pmapv_id",
                    ):
                        self.assertIn(key, actual)
                        self.assertEqual(
                            actual.get(key), present(expected.get(key))
                        )

    async def test_whole_home_preferences_match_soho_schedule(self):
        with ZipFile(APK) as apk:
            snapshot = simulated_shadow(apk, "soho")
        reported = snapshot["state"]["reported"]
        robot = simulated_robot(snapshot)
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        preferences = CleaningPreferences(
            passes=CleaningPasses.SINGLE,
            vacuum_power=VacuumPower.NORMAL,
            careful_drive=False,
        )
        entry = ScheduledCleaning(
            days=frozenset(
                {
                    Day.MONDAY,
                    Day.TUESDAY,
                    Day.WEDNESDAY,
                    Day.THURSDAY,
                    Day.FRIDAY,
                }
            ),
            local_time=time(9),
            enabled=True,
            repeats_weekly=True,
            preferences=preferences,
        )
        await controls.replace_schedule(robot, [entry])
        desired = publisher.last_shadow_update
        assert "cleanSchedule2" in desired
        self.assertEqual(
            desired["cleanSchedule2"],
            reported.get("cleanSchedule2"),
        )

    async def test_scheduled_rooms_match_android_simulator(self):
        publisher = PublisherMock()
        controls = ControlClient(publisher, robot_topic_prefix="test")
        with ZipFile(APK) as apk:
            for family in ("lewis", "ruby", "sapphire", "topaz"):
                with self.subTest(family=family):
                    robot, floor, _, reported = self.simulator(apk, family)
                    if family == "lewis":
                        indices = (0, 1, 2)
                        days = frozenset({Day.SATURDAY, Day.SUNDAY})
                        hour = 18
                    else:
                        indices = (5, 1, 2, 6)
                        days = frozenset({Day.TUESDAY, Day.THURSDAY})
                        hour = 9
                    rooms = list(present(floor.rooms))
                    entry = ScheduledCleaning(
                        days=days,
                        local_time=time(hour),
                        enabled=False,
                        repeats_weekly=True,
                        areas=ScheduledAreas(
                            smart_map=floor,
                            ordered=True,
                            targets=tuple(
                                AreaTarget(rooms[i], AreaType.ROOM)
                                for i in indices
                            ),
                        ),
                    )
                    await controls.replace_schedule(robot, [entry])
                    desired = publisher.last_shadow_update
                    assert "cleanSchedule2" in desired
                    (actual,) = desired["cleanSchedule2"]
                    if "cmdStr" in actual:
                        actual["cmd"] = cast(
                            "CommandPayload",
                            json.loads(actual.pop("cmdStr").replace("'", '"')),
                        )
                    if "cleanSchedule2" not in reported:
                        self.fail(f"Missing multi-entry schedule for {family}")
                    expected = next(
                        row
                        for row in reported["cleanSchedule2"]
                        if "cmd" in row and "regions" in row["cmd"]
                    )
                    self.assertEqual(actual, expected)
