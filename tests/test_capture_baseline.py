"""Check the integrity of the optional private Classic corpus offline."""

import json
import unittest
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import cast

from roombapy_cloud import MissionOutcome
from roombapy_cloud.maintenance import PartsResponse, parse_part_life
from roombapy_cloud.maps import MapRecord, parse_smart_maps
from roombapy_cloud.missions import (
    HistoryRecord,
    IntervalKind,
    parse_mission_history,
)
from roombapy_cloud.shadows import (
    ShadowSnapshot,
    parse_current_state,
    parse_settings,
)
from roombapy_cloud.sku import SkuType, classify_sku

CAPTURES = Path(__file__).resolve().parents[1] / ".local/classic_j7"
CLOUD = CAPTURES / "cloud"
MQTT = CAPTURES / "mqtt"


@unittest.skipUnless(CLOUD.is_dir(), "Private j7 captures unavailable")
class CaptureBaseline(unittest.TestCase):
    def test_history_preserves_recorded_zeros_and_map_versions(self):
        rows = cast(
            "list[HistoryRecord]",
            json.loads((CLOUD / "missionhistory.json").read_text()),
        )
        missions = parse_mission_history(rows)
        self.assertEqual(len(missions), 33)
        self.assertEqual(sum(m.dirt_events == 0 for m in missions), 33)
        self.assertEqual(sum(m.cleaning_minutes == 0 for m in missions), 7)
        self.assertEqual(sum(m.area_sqft == 0 for m in missions), 7)
        minutes = area = 0
        self.assertEqual(sum(m.maps is None for m in missions), 3)
        for row, mission in zip(rows, missions, strict=True):
            self.assertIs(type(mission.cleaning_minutes), int)
            if mission.area_sqft is None:
                self.fail(f"Missing measurements for mission {mission.number}")
            minutes += mission.cleaning_minutes
            area += mission.area_sqft
            if "pmaps_info" in row:
                if mission.maps is None:
                    self.fail(f"Missing map for mission {mission.number}")
                (version,) = mission.maps
                assert row["pmaps_info"] is not None
                (info,) = row["pmaps_info"]
                self.assertEqual(version.map_id, info["pmap_id"])
                self.assertEqual(version.version_id, info["pmapv_id"])
            else:
                self.assertIsNone(mission.maps)
        self.assertEqual(minutes, 309)
        self.assertEqual(area, 2754)

    def test_final_room_intervals_and_mission_results(self):
        missions = parse_mission_history(
            cast(
                "list[HistoryRecord]",
                json.loads((CLOUD / "missionhistory.json").read_text()),
            )
        )
        self.assertEqual(
            Counter(m.outcome for m in missions),
            {
                MissionOutcome.COMPLETED: 25,
                MissionOutcome.CANCELLED: 4,
                MissionOutcome.CLOCK_ERROR: 3,
                MissionOutcome.STUCK: 1,
            },
        )
        self.assertEqual(sum(m.room_visits is None for m in missions), 3)
        visits = [
            v
            for m in missions
            if m.room_visits is not None
            for v in m.room_visits
        ]
        self.assertEqual(len(visits), 27)
        self.assertEqual(sum(v.elapsed.total_seconds() for v in visits), 14755)
        [(interrupted, stops)] = [
            (m, m.room_visits)
            for m in missions
            if m.outcome is MissionOutcome.CANCELLED and m.room_visits
        ]
        first, second = stops
        self.assertEqual((first.status_code, second.status_code), (4, 5))
        self.assertEqual(
            second.started_at - first.ended_at, timedelta(seconds=5)
        )
        self.assertEqual(interrupted.paused_minutes, 1)
        # Recorded kidnaps, pause, discovery and tentative location interrupt
        # the first visit; tentative location also covers the second visit.
        self.assertEqual(first.net_elapsed, timedelta(seconds=155))
        self.assertEqual(second.net_elapsed, timedelta())
        by_number = {m.number: m for m in missions}
        recorded = by_number[1931].room_visits
        if recorded is None:
            self.fail("Missing room visit for mission 1931")
        (visit,) = recorded
        self.assertEqual(visit.elapsed, timedelta(seconds=577))
        self.assertEqual(visit.net_elapsed, timedelta(seconds=572))
        (drive,) = visit.interruptions
        self.assertIs(drive.kind, IntervalKind.TRAVEL)
        self.assertEqual(
            drive.started_at - visit.started_at, timedelta(seconds=401)
        )
        self.assertEqual(by_number[1922].error_code, 43)
        self.assertEqual(by_number[1917].error_code, 216)

    def test_room_and_zone_share_an_id(self):
        (record,) = cast(
            "list[MapRecord]", json.loads((CLOUD / "pmaps.json").read_text())
        )
        (smart_map,) = parse_smart_maps([record])
        assert "active_pmapv_details" in record
        details = record["active_pmapv_details"]
        assert (
            "active_pmapv" in details
            and "regions" in details
            and "zones" in details
        )
        active = details["active_pmapv"]
        assert "pmap_id" in active and "pmapv_id" in active
        self.assertEqual(smart_map.version.map_id, active["pmap_id"])
        self.assertEqual(smart_map.version.version_id, active["pmapv_id"])
        if smart_map.rooms is None or smart_map.zones is None:
            self.fail("Expected both room and zone names")
        self.assertEqual(len(smart_map.rooms), 9)
        self.assertEqual(len(smart_map.zones), 5)
        self.assertNotEqual(smart_map.rooms["3"], smart_map.zones["3"])
        for room in details["regions"]:
            self.assertEqual(smart_map.rooms[room["id"]], room["name"])
        for zone in details["zones"]:
            self.assertEqual(smart_map.zones[zone["id"]], zone["name"])

    def test_parts_include_zero_and_absent_timestamp(self):
        response = cast(
            "PartsResponse", json.loads((CLOUD / "parts.json").read_text())
        )
        counters = parse_part_life(response)
        self.assertEqual(
            [part.remaining for part in counters], [0, 1260, 9060]
        )
        self.assertEqual([part.used for part in counters], [3949, 8138, 9671])
        self.assertIsNone(counters[2].updated_at)
        for part, row in zip(counters, response["parts"], strict=True):
            self.assertEqual(part.unit, "minutes")
            assert "minutes_remaining" in row
            self.assertEqual(
                part.reported_minutes_remaining, row["minutes_remaining"]
            )


@unittest.skipUnless(MQTT.is_dir(), "Private j7 shadow unavailable")
class ShadowSnapshots(unittest.TestCase):
    def test_charging_snapshot(self):
        state = parse_current_state(
            cast(
                "ShadowSnapshot",
                json.loads(
                    (MQTT / "ro-currentstate.accepted.json").read_text()
                ),
            )
        )
        self.assertEqual(state.battery_percent, 100)
        self.assertTrue(state.bin_present)
        self.assertIs(state.bin_full, False)
        self.assertTrue(state.dock_known)
        self.assertIsNone(state.dock_error_code)
        if state.mission is None:
            self.fail("Missing mission status while charging")
        self.assertEqual(
            (state.mission.cycle, state.mission.phase), ("none", "charge")
        )
        self.assertEqual(state.mission.number, 822)
        self.assertEqual(state.mission.mission_minutes, 0)
        self.assertEqual(state.mission.error_code, 0)

    def test_reported_preferences(self):
        settings = parse_settings(
            cast(
                "ShadowSnapshot",
                json.loads((MQTT / "rw-settings.accepted.json").read_text()),
            )
        )
        self.assertIs(settings.pause_on_full_bin, True)
        self.assertIs(settings.evacuation_allowed, True)
        self.assertIs(settings.two_pass, False)
        self.assertIs(settings.automatic_passes_disabled, False)
        self.assertIs(settings.schedule_on_hold, False)
        self.assertIs(settings.eco_charge, False)
        self.assertIs(settings.child_lock, False)

    def test_reported_sku(self):
        shadow = cast(
            "ShadowSnapshot",
            json.loads((MQTT / "default.accepted.json").read_text()),
        )
        reported = shadow["state"]["reported"]
        assert "sku" in reported
        self.assertIs(classify_sku(reported["sku"]), SkuType.SAPPHIRE)
