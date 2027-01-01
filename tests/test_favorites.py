"""Constructed Classic favorites, mission and schedule command records."""

import unittest
from typing import TYPE_CHECKING, cast, override

from roombapy_cloud import CommandName, OperatingMode, PadWetness
from roombapy_cloud.commands import AreaType, CommandParameters, CommandPayload
from roombapy_cloud.favorites import FavoriteRecord, parse_favorites
from roombapy_cloud.maps import MapRecord, SmartMap, parse_smart_maps
from roombapy_cloud.missions import parse_mission_history
from roombapy_cloud.shadows import (
    parse_current_state,
    parse_schedule,
    parse_unnamed_shadow,
)
from tests.assertions import present
from tests.fixtures import MISSION, MISSION_STATUS

if TYPE_CHECKING:
    from roombapy_cloud.schedules import ScheduleRow
    from roombapy_cloud.shadows import ReportedFields, ShadowSnapshot


class FavoriteCommands(unittest.TestCase):
    def test_teaming_and_hidden_favorites_keep_command_order(self):
        (favorite,) = parse_favorites(
            [
                {"favorite_id": "old", "deleted": True},
                {
                    "favorite_id": "routine",
                    "name": "Morning",
                    "order": "series",
                    "hidden": True,
                    "cloud_capable": False,
                    "commanddefs": [
                        {
                            "command": "start",
                            "robot_id": "vacuum",
                            "select_all": True,
                        },
                        {
                            "command": "start",
                            "robot_id": "mop",
                            "ordered": 0,
                            "pmap_id": "map",
                            "user_pmapv_id": "version",
                            "regions": [
                                {"region_id": "3", "type": "rid"},
                                {"region_id": "3", "type": "zid"},
                            ],
                        },
                    ],
                },
            ]
        )
        self.assertEqual(favorite.name, "Morning")
        self.assertTrue(favorite.hidden)
        self.assertFalse(favorite.cloud_capable)
        self.assertEqual(favorite.display_order, 0)
        self.assertFalse(favorite.is_default)
        first, second = favorite.commands
        self.assertEqual((first.robot_id, second.robot_id), ("vacuum", "mop"))
        self.assertIs(first.select_all, True)
        self.assertIsNone(first.targets)
        self.assertEqual(
            (second.map_id, second.user_map_version_id), ("map", "version")
        )
        self.assertIs(second.ordered, False)
        room, zone = present(second.targets)
        self.assertEqual(room.area_id, zone.area_id)
        self.assertIs(room.kind, AreaType.ROOM)
        self.assertIs(zone.kind, AreaType.ZONE)

    def test_requested_targets_are_independent_of_visits(self):
        cmd: CommandPayload = {
            "command": "start",
            "favorite_id": "routine",
            "ordered": 1,
            "regions": [
                {"region_id": "5"},
                {"region_id": "6", "type": "other"},
            ],
        }
        (mission,) = parse_mission_history(
            [
                {
                    **MISSION,
                    "nMssn": 1,
                    "startTime": 0,
                    "cmd": cmd,
                    "timeline": {"finEvents": []},
                }
            ]
        )
        schedule = parse_schedule(
            {
                "timestamp": 0,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "enabled": True,
                                "type": 0,
                                "start": {"day": [0], "hour": 7, "min": 30},
                                "cmd": cmd,
                            }
                        ]
                    }
                },
            }
        )
        (entry,) = present(schedule.entries)
        self.assertEqual(entry.command, mission.command)
        command = present(mission.command)
        self.assertEqual(command.favorite_id, "routine")
        self.assertIs(command.ordered, True)
        targets = present(command.targets)
        self.assertIsNone(targets[0].kind)
        self.assertEqual(targets[1].kind, "other")
        self.assertEqual(mission.room_visits, ())

    def test_schedule_links_preserve_disabled_and_repeated_entries(
        self,
    ) -> None:
        favorite, other = parse_favorites(
            [{"favorite_id": "one"}, {"favorite_id": "two"}]
        )
        entry: ScheduleRow = {
            "enabled": True,
            "type": 0,
            "start": {"day": [0], "hour": 7, "min": 30},
        }
        reported: ReportedFields = {}
        snapshot: ShadowSnapshot = {
            "timestamp": 0,
            "state": {"reported": reported},
        }
        self.assertIsNone(
            parse_schedule(snapshot).entries_for_favorite(favorite)
        )
        reported["cleanSchedule2"] = [
            {**entry, "cmd": {"favorite_id": "one"}},
            {**entry, "cmd": {"command": "start"}},
            {**entry, "enabled": False, "cmdStr": "{'favorite_id':'one'}"},
            {**entry, "cmd": {"command": "start", "favorite_id": ""}},
            {**entry, "cmdStr": "{'command':'start','favorite_id':''}"},
        ]
        schedule = parse_schedule(snapshot)
        entries = present(schedule.entries)
        self.assertEqual(
            schedule.entries_for_favorite(favorite),
            (entries[0], entries[2]),
        )
        self.assertEqual(schedule.entries_for_favorite(other), ())
        # Classic 04f3924c treats the empty link as an ordinary start.
        for index in (1, 3, 4):
            self.assertIsNone(entries[index].command.favorite_id)
            self.assertIs(entries[index].command.name, CommandName.START)

    def test_invalid_flags_cannot_silently_hide_or_reorder_commands(self):
        with self.assertRaises(TypeError):
            parse_favorites(
                [
                    cast(
                        "FavoriteRecord",
                        cast(
                            "object",
                            {"favorite_id": "one", "deleted": "false"},
                        ),
                    )
                ]
            )
        with self.assertRaises(TypeError):
            parse_favorites(
                [
                    {
                        "favorite_id": "two",
                        "commanddefs": [
                            cast(
                                "CommandPayload",
                                cast(
                                    "object",
                                    {"command": "start", "ordered": "0"},
                                ),
                            )
                        ],
                    }
                ]
            )

    def test_classic_defaults_for_an_unflagged_favorite(self) -> None:
        (favorite,) = parse_favorites([{"favorite_id": "morning"}])
        self.assertTrue(favorite.cloud_capable)
        self.assertFalse(favorite.is_default)
        self.assertFalse(favorite.hidden)
        self.assertEqual(favorite.display_order, 0)

    def test_empty_favorites(self):
        self.assertEqual(parse_favorites([]), [])

    def test_room_parameters_do_not_inherit_or_overwrite_command_settings(
        self,
    ):
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "demo",
                    "commanddefs": [
                        {
                            "command": "start",
                            "params": {
                                "operatingMode": 6,
                                "twoPass": True,
                                "team": {"team_id": "private-team"},
                            },
                            "regions": [
                                {
                                    "region_id": "2",
                                    "type": "rid",
                                    "params": {
                                        "operatingMode": 2,
                                        "twoPass": False,
                                        "padWetness": {
                                            "disposable": 1,
                                            "reusable": 2,
                                        },
                                        "swScrub": 0,
                                    },
                                },
                                {"region_id": "2", "type": "zid"},
                            ],
                        }
                    ],
                }
            ]
        )
        (command,) = favorite.commands
        params = present(command.parameters)
        self.assertEqual(
            params.operating_mode,
            OperatingMode.VACUUMING | OperatingMode.MOPPING,
        )
        self.assertTrue(params.two_pass)
        self.assertEqual(params.team_id, "private-team")
        self.assertIn("private-team", repr(favorite))
        room, zone = present(command.targets)
        room_params = present(room.parameters)
        self.assertIs(room_params.operating_mode, OperatingMode.VACUUMING)
        self.assertIs(room_params.two_pass, False)
        self.assertIs(room_params.reusable_pad_wetness, PadWetness.MODERATE)
        self.assertIs(room_params.disposable_pad_wetness, PadWetness.DAMP)
        self.assertIs(room_params.scrub, False)
        self.assertIsNone(room_params.team_id)
        self.assertIsNone(zone.parameters)

    def test_live_operating_mode_preserves_zero_and_unknown_bits(self):
        for code in (0, 6, 1026):
            state = parse_current_state(
                {
                    "timestamp": 1,
                    "state": {
                        "reported": {
                            "cleanMissionStatus": {
                                **MISSION_STATUS,
                                "operatingMode": code,
                            }
                        }
                    },
                }
            )
            mission = present(state.mission)
            self.assertIsInstance(mission.operating_mode, OperatingMode)
            self.assertEqual(int(present(mission.operating_mode)), code)
            self.assertEqual(
                OperatingMode.VACUUMING in present(mission.operating_mode),
                code != 0,
            )

    def test_command_preferences_are_shared_between_history_and_schedules(
        self,
    ):
        params: CommandParameters = {
            "carpetBoost": True,
            "vacHigh": False,
            "gentleMode": 0,
            "noAutoPasses": True,
        }
        command: CommandPayload = {"command": "start", "params": params}
        (run,) = parse_mission_history(
            [{**MISSION, "nMssn": 7, "timestamp": 1, "cmd": command}]
        )
        schedule = parse_schedule(
            {
                "timestamp": 1,
                "state": {
                    "reported": {
                        "cleanSchedule2": [
                            {
                                "enabled": True,
                                "type": 0,
                                "start": {"day": [1], "hour": 9, "min": 0},
                                "cmdStr": "{'command':'start','params':{'carpetBoost':true,'vacHigh':false,'gentleMode':0,'noAutoPasses':true}}",
                            }
                        ]
                    }
                },
            }
        )
        parsed_command = present(run.command)
        parsed_params = present(parsed_command.parameters)
        self.assertEqual(
            parsed_params,
            present(schedule.entries)[0].command.parameters,
        )
        self.assertIs(parsed_params.high_vacuum, False)
        self.assertIs(parsed_params.automatic_passes_disabled, True)
        self.assertIsNone(parsed_params.two_pass)
        self.assertIs(parsed_params.careful_drive, False)


class SavedTargetNames(unittest.TestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.floor: MapRecord
        self.maps: list[SmartMap]
        self.command: CommandPayload

    @override
    def setUp(self) -> None:
        self.floor = {
            "pmap_id": "floor",
            "active_pmapv_id": "active",
            "user_pmapv_id": "edit",
            "robot_ids": ["vacuum", "mop"],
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
                    }
                ],
                "zones": [{"id": "3", "name": "Table"}],
            },
        }
        self.maps = parse_smart_maps([self.floor])
        self.command = {
            "command": "start",
            "pmap_id": "floor",
            "user_pmapv_id": "edit",
            "regions": [
                {"region_id": "3", "type": "rid"},
                {"region_id": "3", "type": "zid"},
            ],
        }

    def test_refresh_removes_names_and_policies_from_unmatched_revisions(self):
        (saved,) = parse_favorites(
            [
                {
                    "favorite_id": "one",
                    "commanddefs": [{**self.command, "robot_id": "mop"}],
                }
            ],
            smart_maps=self.maps,
        )
        changed = parse_smart_maps(
            [{**self.floor, "user_pmapv_id": "different"}]
        )
        refreshed = saved.with_area_names(changed)
        targets = present(refreshed.commands[0].targets)
        self.assertEqual([a.name for a in targets], [None, None])
        self.assertIsNone(targets[0].area_policy)
        self.assertEqual(present(saved.commands[0].targets)[0].name, "Kitchen")

    def test_shared_map_in_account_favorite_keeps_each_command_and_target(
        self,
    ):
        commands: list[CommandPayload] = [
            {**self.command, "robot_id": robot}
            for robot in ("vacuum", "mop", "other")
        ]
        rows: list[FavoriteRecord] = [
            {"favorite_id": "routine", "commanddefs": commands}
        ]
        (favorite,) = parse_favorites(rows, smart_maps=iter(self.maps))
        vacuum, mop, other = favorite.commands
        for command in (vacuum, mop):
            room, zone = present(command.targets)
            self.assertFalse(present(room.area_policy).mopping_allowed)
            self.assertIsNone(zone.area_policy)
            self.assertEqual(
                [target.name for target in present(command.targets)],
                ["Kitchen", "Table"],
            )
        targets = present(other.targets)
        self.assertEqual([target.name for target in targets], [None, None])
        self.assertIsNone(targets[0].area_policy)
        self.assertIn("Kitchen", repr(favorite))
        self.assertEqual([favorite], parse_favorites(rows))

    def test_versions_are_not_interchangeable_and_untyped_ids_are_not_guessed(
        self,
    ):
        versions_cases: tuple[tuple[CommandPayload, str | None], ...] = (
            ({"pmapv_id": "active"}, "Kitchen"),
            ({"user_pmapv_id": "edit"}, "Kitchen"),
            ({"pmapv_id": "edit"}, None),
            ({"user_pmapv_id": "active"}, None),
            ({"pmapv_id": "active", "user_pmapv_id": "stale"}, None),
        )
        for versions, expected in versions_cases:
            with self.subTest(versions=versions):
                cmd: CommandPayload = {
                    "command": "start",
                    "robot_id": "mop",
                    "pmap_id": "floor",
                    "regions": [
                        {"region_id": "3", "type": "rid"},
                        {"region_id": "3"},
                        {"region_id": "3", "type": "unknown"},
                    ],
                }
                cmd.update(versions)
                (favorite,) = parse_favorites(
                    [{"favorite_id": "one", "commanddefs": [cmd]}],
                    smart_maps=self.maps,
                )
                self.assertEqual(
                    [t.name for t in present(favorite.commands[0].targets)],
                    [expected, None, None],
                )

    def test_conflicting_shared_area_labels_stay_unresolved(self):
        other: MapRecord = {
            **self.floor,
            "active_pmapv_details": {
                "regions": [{"id": "3", "name": "Different"}]
            },
        }
        maps = [
            *parse_smart_maps([self.floor], robot_id="vacuum"),
            *parse_smart_maps([other], robot_id="mop"),
        ]
        (favorite,) = parse_favorites(
            [
                {
                    "favorite_id": "two",
                    "commanddefs": [{**self.command, "robot_id": "vacuum"}],
                }
            ],
            smart_maps=maps,
        )
        self.assertEqual(
            [t.name for t in favorite.commands[0].targets or ()], [None, None]
        )

    def test_ambiguous_version_and_unknown_robot_leave_names_unresolved(self):
        maps = parse_smart_maps(
            [self.floor, {**self.floor, "active_pmapv_id": "other"}]
        )
        commands: tuple[CommandPayload, ...] = (
            self.command,
            {**self.command, "robot_id": "mop"},
        )
        for command in commands:
            (favorite,) = parse_favorites(
                [{"favorite_id": "one", "commanddefs": [command]}],
                smart_maps=maps,
            )
            self.assertIsNone(present(favorite.commands[0].targets)[0].name)

    def test_schedule_uses_reporting_robot_and_handles_both_command_encodings(
        self,
    ):
        entry: ScheduleRow = {
            "enabled": True,
            "type": 0,
            "start": {"hour": 7, "min": 30, "day": [1]},
        }
        entries: list[ScheduleRow] = [
            {**entry, "cmd": self.command},
            {
                **entry,
                "cmdStr": "{'command':'start','pmap_id':'floor','user_pmapv_id':'edit','regions':[{'type':'zid','region_id':'3'}]}",
            },
            {**entry, "cmd": {**self.command, "robot_id": "vacuum"}},
        ]
        snapshot: ShadowSnapshot = {
            "timestamp": 0,
            "state": {"reported": {"cleanSchedule2": entries}},
        }
        schedule = parse_unnamed_shadow(
            snapshot, robot_id="mop", smart_maps=iter(self.maps)
        ).schedule
        self.assertEqual(
            [
                present(e.command.targets)[0].name
                for e in present(schedule.entries)
            ],
            ["Kitchen", "Table", None],
        )
