"""Portable Classic action availability from typed shadow and capability data."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from typing import Unpack

from roombapy_cloud import (
    Action,
    ActionAvailability,
    ActionReason,
    ActionState,
    Cleaning,
    CleaningPreferences,
    OperatingMode,
    PartLife,
    ReasonCode,
    ReasonSource,
    RobotActions,
    part_reset_availability,
    robot_actions,
)
from roombapy_cloud.account import (
    AccountRobot,
    CapabilityFields,
    parse_account_robots,
)
from roombapy_cloud.commands import prepare_cleaning
from roombapy_cloud.docks import DockFields, DockMode
from roombapy_cloud.maintenance import (
    PartCategory,
    PartHealth,
    PartResetBy,
    PartUnit,
)
from roombapy_cloud.maps import AreaPolicy, MapRecord, parse_smart_maps
from roombapy_cloud.readiness import ReadinessReason
from roombapy_cloud.shadows import (
    CurrentState,
    MissionStatusFields,
    ReportedFields,
    RobotSettings,
    parse_current_state,
    parse_settings,
)
from tests.assertions import present
from tests.fixtures import MISSION_STATUS


def account_robot(
    sku: str = "i710020", **cap: Unpack[CapabilityFields]
) -> AccountRobot:
    (robot,) = parse_account_robots(
        {
            "robots": {
                "unit": {
                    "sku": sku,
                    "password": "dummy",
                    "cap": cap,
                }
            }
        }
    )
    return robot


def current(
    *,
    cycle: str = "none",
    phase: str = "stop",
    not_ready: int = 0,
    conditional: list[int] | None = None,
    bin_present: bool = True,
    bin_full: bool = False,
    tank_level: int | None = None,
    dock: DockFields | None = None,
) -> CurrentState:
    status: MissionStatusFields = {
        **MISSION_STATUS,
        "cycle": cycle,
        "phase": phase,
        "notReady": not_ready,
    }
    if conditional is not None:
        status["condNotReady"] = conditional
    reported: ReportedFields = {
        "cleanMissionStatus": status,
        "bin": {"present": bin_present, "full": bin_full},
    }
    if tank_level is not None:
        reported["tankLvl"] = tank_level
    if dock is not None:
        reported["dock"] = dock
    return parse_current_state(
        {"timestamp": 1000, "version": 1, "state": {"reported": reported}},
        robot_id="unit",
    )


def settings(
    *,
    child_lock: bool | None = None,
    evac_allowed: bool | None = None,
    refill_allowed: bool | None = None,
) -> RobotSettings:
    reported: ReportedFields = {}
    if child_lock is not None:
        reported["childLock"] = child_lock
    if evac_allowed is not None:
        reported["evacAllowed"] = int(evac_allowed)
    if refill_allowed is not None:
        reported["frAllowed"] = int(refill_allowed)
    return parse_settings(
        {"timestamp": 1000, "state": {"reported": reported}},
        robot_id="unit",
    )


def ready_dock(**overrides: Unpack[DockFields]) -> DockFields:
    dock: DockFields = {
        "known": True,
        "cap": {"evac": 1, "fr": 1, "pw": 2, "pd": 1},
        "state": 301,
        "frState": 401,
        "pwState": 601,
        "pdState": 701,
    }
    dock.update(overrides)
    return dock


def part(
    *,
    part_id: str = "brush",
    counter: int = 50,
    reset_by: PartResetBy | str | None = None,
) -> PartLife:
    return PartLife(
        robot_id="unit",
        part_id=part_id,
        category=PartCategory.MAINTENANCE,
        unit=PartUnit.MINUTES,
        used=100,
        remaining=100,
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        counter=counter,
        reset_by=reset_by,
    )


def reason_codes(availability: ActionAvailability) -> list[ReasonCode]:
    return [reason.code for reason in availability.reasons]


class ActionAvailabilityTests(unittest.TestCase):
    def test_idle_robot_reports_commands_and_all_dock_controls(self):
        robot = account_robot(maps=3, pmaps=11, mc=2, oMode=6, binFullDetect=2)
        report = robot_actions(
            robot,
            current(dock=ready_dock()),
            settings(
                child_lock=True,
                evac_allowed=True,
                refill_allowed=True,
            ),
        )
        self.assertEqual(report.robot_id, "unit")
        self.assertEqual(
            set(report.actions), set(Action) - {Action.RESET_PART}
        )
        for action in (
            Action.START,
            Action.SPOT,
            Action.DOCK,
            Action.FIND,
            Action.START_MAPPING,
            Action.EVACUATE,
            Action.REFILL,
            Action.WASH_PAD,
            Action.DRY_PAD,
            Action.FLUSH_SLUICE,
            Action.SET_CHILD_LOCK,
        ):
            with self.subTest(action=action):
                self.assertTrue(report[action].available)
                self.assertEqual(report[action].reasons, ())
        self.assertEqual(report[Action.FIND].state, ActionState.AVAILABLE)
        self.assertIs(report.child_lock, True)
        for action in (
            Action.PAUSE,
            Action.RESUME,
            Action.STOP,
            Action.SKIP,
            Action.STOP_EVACUATION,
            Action.STOP_REFILL,
            Action.STOP_PAD_WASH,
            Action.STOP_PAD_DRY,
        ):
            with self.subTest(inactive=action):
                availability = report[action]
                self.assertIs(availability.state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.MISSION_NOT_ACTIVE,
            reason_codes(report[Action.STOP]),
        )
        self.assertIn(
            ReasonCode.MISSION_NOT_ACTIVE,
            reason_codes(report[Action.PAUSE]),
        )
        self.assertIn(
            ReasonCode.MISSION_NOT_CLEANING,
            reason_codes(report[Action.SKIP]),
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(report[Action.STOP_REFILL]),
        )
        self.assertIs(
            robot.capabilities.supports_start_mission_with_bin_full, True
        )
        self.assertIs(robot.capabilities.operating_modes, OperatingMode(6))

    def test_bin_full_detection_capability_variants(self):
        for value, expected in ((1, False), (2, True)):
            with self.subTest(value=value):
                robot = account_robot(binFullDetect=value)
                self.assertIs(
                    robot.capabilities.supports_start_mission_with_bin_full,
                    expected,
                )
        self.assertIsNone(
            account_robot().capabilities.supports_start_mission_with_bin_full
        )

    def test_mission_phases_for_start_pause_resume_stop_and_skip(self):
        robot = account_robot(maps=3, pmaps=11, mc=2)

        running = robot_actions(robot, current(cycle="clean", phase="run"))
        self.assertTrue(running[Action.PAUSE].available)
        self.assertTrue(running[Action.STOP].available)
        self.assertTrue(running[Action.SKIP].available)
        self.assertTrue(running[Action.SPOT].available)
        self.assertTrue(running[Action.DOCK].available)
        self.assertIs(running[Action.START].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.MISSION_ACTIVE,
            reason_codes(running[Action.START]),
        )
        self.assertIn(
            ReasonCode.MISSION_RUNNING,
            reason_codes(running[Action.RESUME]),
        )

        paused = robot_actions(robot, current(cycle="clean", phase="stop"))
        self.assertTrue(paused[Action.RESUME].available)
        self.assertTrue(paused[Action.STOP].available)
        self.assertIs(paused[Action.PAUSE].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.MISSION_PAUSED,
            reason_codes(paused[Action.PAUSE]),
        )
        self.assertIs(paused[Action.SKIP].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.MISSION_PAUSED,
            reason_codes(paused[Action.SKIP]),
        )
        self.assertIs(paused[Action.START].state, ActionState.UNAVAILABLE)

        charging = robot_actions(
            robot, current(cycle="clean", phase="hmMidMsn")
        )
        self.assertTrue(charging[Action.RESUME].available)
        self.assertIn(
            ReasonCode.MISSION_CHARGING,
            reason_codes(charging[Action.PAUSE]),
        )
        self.assertIn(
            ReasonCode.MISSION_CHARGING,
            reason_codes(charging[Action.SKIP]),
        )

        on_charger = robot_actions(
            robot, current(cycle="none", phase="charge")
        )
        self.assertIs(on_charger[Action.SPOT].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.ROBOT_ON_DOCK,
            reason_codes(on_charger[Action.SPOT]),
        )
        self.assertIs(on_charger[Action.DOCK].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.ROBOT_ON_DOCK,
            reason_codes(on_charger[Action.DOCK]),
        )
        self.assertTrue(on_charger[Action.START].available)

        stuck = robot_actions(robot, current(cycle="clean", phase="stuck"))
        self.assertIs(stuck[Action.START].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.MISSION_ACTIVE,
            reason_codes(stuck[Action.START]),
        )
        self.assertIn(
            ReasonCode.MISSION_FAULT,
            reason_codes(stuck[Action.PAUSE]),
        )
        self.assertIn(
            ReasonCode.MISSION_FAULT,
            reason_codes(stuck[Action.RESUME]),
        )
        self.assertIn(
            ReasonCode.MISSION_FAULT,
            reason_codes(stuck[Action.SKIP]),
        )

        returning = robot_actions(
            robot, current(cycle="clean", phase="hmPostMsn")
        )
        self.assertIn(
            ReasonCode.MISSION_RETURNING,
            reason_codes(returning[Action.SKIP]),
        )
        self.assertIn(
            ReasonCode.MISSION_RETURNING,
            reason_codes(returning[Action.RESUME]),
        )

        unknown = robot_actions(robot, current(cycle="future", phase="run"))
        for action in (
            Action.START,
            Action.SPOT,
            Action.PAUSE,
            Action.RESUME,
            Action.STOP,
            Action.DOCK,
            Action.SKIP,
        ):
            with self.subTest(unknown=action):
                self.assertIs(unknown[action].state, ActionState.UNKNOWN)
                self.assertIn(
                    ReasonCode.MISSION_STATE_UNKNOWN,
                    reason_codes(unknown[action]),
                )

    def test_missing_state_and_phase_are_unknown(self):
        robot = account_robot(maps=3, pmaps=11, mc=2)
        missing = robot_actions(robot)
        self.assertIs(missing[Action.START].state, ActionState.UNKNOWN)
        self.assertIn(
            ReasonCode.MISSION_STATE_UNKNOWN,
            reason_codes(missing[Action.START]),
        )
        for action in (
            Action.EVACUATE,
            Action.REFILL,
            Action.WASH_PAD,
            Action.DRY_PAD,
            Action.FLUSH_SLUICE,
            Action.STOP_EVACUATION,
            Action.STOP_REFILL,
            Action.STOP_PAD_WASH,
            Action.STOP_PAD_DRY,
        ):
            with self.subTest(missing_dock=action):
                self.assertIs(missing[action].state, ActionState.UNKNOWN)
                self.assertIn(
                    ReasonCode.DOCK_STATE_UNKNOWN,
                    reason_codes(missing[action]),
                )
        no_dock = robot_actions(robot, current())
        self.assertIs(no_dock[Action.EVACUATE].state, ActionState.UNKNOWN)
        no_dock_known = robot_actions(robot, current(dock={"known": False}))
        self.assertIs(
            no_dock_known[Action.EVACUATE].state,
            ActionState.UNSUPPORTED,
        )
        self.assertEqual(
            no_dock_known[Action.EVACUATE].reasons[0].capability, "dock"
        )

    def test_readiness_codes_include_consumable_reasons(self):
        robot = account_robot(maps=3, pmaps=11)
        for code, expected_source, expected_code in (
            (7, ReasonSource.CONSUMABLE, ReasonCode.BIN_MISSING),
            (16, ReasonSource.CONSUMABLE, ReasonCode.BIN_FULL),
            (31, ReasonSource.CONSUMABLE, ReasonCode.TANK_LOW),
            (6, ReasonSource.READINESS, ReasonCode.READINESS_REFUSES),
        ):
            with self.subTest(code=code):
                availability = robot_actions(robot, current(not_ready=code))[
                    Action.START
                ]
                self.assertIs(availability.state, ActionState.UNAVAILABLE)
                first = availability.reasons[0]
                self.assertIs(first.source, expected_source)
                self.assertIs(first.code, expected_code)
                self.assertIs(first.readiness, ReadinessReason(code))
        unknown_code = robot_actions(robot, current(not_ready=99))[
            Action.START
        ]
        self.assertIs(unknown_code.state, ActionState.UNAVAILABLE)
        self.assertEqual(
            unknown_code.reasons,
            (
                ActionReason(
                    ReasonCode.READINESS_REFUSES,
                    readiness=ReadinessReason.UNKNOWN,
                ),
            ),
        )

        conditional = robot_actions(robot, current(conditional=[216, 231]))[
            Action.START
        ]
        self.assertIs(conditional.state, ActionState.UNAVAILABLE)
        conditional_reason = next(
            reason
            for reason in conditional.reasons
            if reason.code is ReasonCode.CONDITIONAL_READINESS_REFUSES
        )
        self.assertEqual(
            conditional_reason.conditional_readiness,
            (ReadinessReason.BIN_FULL, ReadinessReason.TANK_LOW),
        )
        self.assertIn(ReasonCode.BIN_FULL, reason_codes(conditional))
        self.assertIn(ReasonCode.TANK_LOW, reason_codes(conditional))

    def test_region_policies_block_only_disallowed_requested_mode(self):
        robot = account_robot(maps=3, pmaps=11, mc=2)
        records: list[MapRecord] = [
            {
                "pmap_id": "floor",
                "active_pmapv_id": "active",
                "user_pmapv_id": "edit",
                "robot_ids": ["unit"],
                "active_pmapv_details": {
                    "regions": [
                        {
                            "id": "1",
                            "name": "Kitchen",
                            "policies": {
                                "odoa_mode": 0,
                                "disabled_operating_modes": int(
                                    OperatingMode.VACUUMING
                                ),
                                "override_operating_modes": 0,
                            },
                        },
                        {
                            "id": "2",
                            "name": "Hall",
                            "policies": {
                                "odoa_mode": 0,
                                "disabled_operating_modes": int(
                                    OperatingMode.VACUUMING
                                ),
                                "override_operating_modes": int(
                                    OperatingMode.VACUUMING
                                ),
                            },
                        },
                    ]
                },
            }
        ]
        (floor,) = parse_smart_maps(records, robot_id="unit")
        blocked = prepare_cleaning(
            Cleaning.for_areas(robot, [floor.room("Kitchen")])
        )
        availability = robot_actions(robot, current(), cleaning=blocked)[
            Action.START
        ]
        self.assertIs(availability.state, ActionState.UNAVAILABLE)
        self.assertIn(
            ActionReason(
                ReasonCode.REGION_POLICY_BLOCKS_MODE,
                area_id="1",
            ),
            availability.reasons,
        )
        allowed = prepare_cleaning(
            Cleaning.for_areas(robot, [floor.room("Hall")])
        )
        self.assertTrue(
            robot_actions(robot, current(), cleaning=allowed)[
                Action.START
            ].available
        )

        combo = account_robot("xst0020", maps=3, pmaps=11, oMode=256, mc=2)
        mop_records: list[MapRecord] = [
            {
                **records[0],
                "active_pmapv_details": {
                    "regions": [
                        {
                            "id": "1",
                            "name": "Kitchen",
                            "policies": {
                                "odoa_mode": 0,
                                "disabled_operating_modes": int(
                                    OperatingMode.MOPPING
                                ),
                                "override_operating_modes": 0,
                            },
                        }
                    ]
                },
            }
        ]
        (combo_floor,) = parse_smart_maps(mop_records, robot_id="unit")
        mop_cleaning = prepare_cleaning(
            Cleaning.for_areas(
                combo,
                [
                    replace(
                        combo_floor.room("Kitchen"),
                        preferences=CleaningPreferences(
                            operating_mode=OperatingMode.MOPPING
                        ),
                    )
                ],
            )
        )
        mop_start = robot_actions(combo, current(), cleaning=mop_cleaning)[
            Action.START
        ]
        self.assertFalse(mop_start.available)
        self.assertIn(
            ReasonCode.REGION_POLICY_BLOCKS_MODE,
            reason_codes(mop_start),
        )
        allowed_mop_floor = replace(
            combo_floor,
            room_policies={
                "1": AreaPolicy(
                    obstacle_avoidance=0,
                    disabled_modes=OperatingMode.MOPPING,
                    override_modes=OperatingMode.MOPPING,
                )
            },
        )
        mop_allowed = prepare_cleaning(
            Cleaning.for_areas(
                combo,
                [
                    replace(
                        allowed_mop_floor.room("Kitchen"),
                        preferences=CleaningPreferences(
                            operating_mode=OperatingMode.MOPPING
                        ),
                    )
                ],
            )
        )
        self.assertTrue(
            robot_actions(combo, current(), cleaning=mop_allowed)[
                Action.START
            ].available
        )

    def test_skip_capability_is_explicit(self):
        unsupported = account_robot(maps=3, pmaps=11, mc=1)
        report = robot_actions(
            unsupported, current(cycle="clean", phase="run")
        )
        self.assertIs(report[Action.SKIP].state, ActionState.UNSUPPORTED)
        self.assertIn(
            ActionReason(
                ReasonCode.CAPABILITY_UNSUPPORTED,
                capability="skip",
            ),
            report[Action.SKIP].reasons,
        )
        unknown = account_robot(maps=3, pmaps=11)
        self.assertIs(
            robot_actions(unknown, current(cycle="clean", phase="run"))[
                Action.SKIP
            ].state,
            ActionState.UNKNOWN,
        )
        self.assertIn(
            ActionReason(
                ReasonCode.CAPABILITY_UNKNOWN,
                capability="skip",
            ),
            robot_actions(unknown)[Action.SKIP].reasons,
        )

    def test_mapping_capability(self):
        self.assertTrue(
            robot_actions(account_robot(maps=3, pmaps=11))[
                Action.START_MAPPING
            ].available
        )
        unsupported = robot_actions(account_robot(maps=2))[
            Action.START_MAPPING
        ]
        self.assertIs(unsupported.state, ActionState.UNSUPPORTED)
        self.assertIn(
            ReasonCode.CAPABILITY_UNSUPPORTED,
            reason_codes(unsupported),
        )
        unknown = robot_actions(account_robot())[Action.START_MAPPING]
        self.assertIs(unknown.state, ActionState.UNKNOWN)
        self.assertIn(ReasonCode.CAPABILITY_UNKNOWN, reason_codes(unknown))

    def test_evacuation_setting_capability_and_modes(self):
        robot = account_robot(maps=3, pmaps=11)
        ready = settings(evac_allowed=True)
        self.assertTrue(
            robot_actions(robot, current(dock=ready_dock()), ready)[
                Action.EVACUATE
            ].available
        )
        for value, state, code in (
            (False, ActionState.UNAVAILABLE, ReasonCode.SETTING_DISABLED),
            (None, ActionState.UNKNOWN, ReasonCode.SETTING_UNKNOWN),
        ):
            with self.subTest(evac_allowed=value):
                availability = robot_actions(
                    robot,
                    current(dock=ready_dock()),
                    settings(evac_allowed=value),
                )[Action.EVACUATE]
                self.assertIs(availability.state, state)
                self.assertIn(code, reason_codes(availability))
        busy = robot_actions(
            robot,
            current(dock=ready_dock(state=302)),
            ready,
        )
        self.assertIs(busy[Action.EVACUATE].state, ActionState.UNAVAILABLE)
        self.assertIn(
            ReasonCode.DOCK_BUSY, reason_codes(busy[Action.EVACUATE])
        )
        self.assertIs(
            busy[Action.EVACUATE].reasons[0].dock_mode, DockMode.IN_PROGRESS
        )
        self.assertEqual(busy[Action.EVACUATE].reasons[0].dock_state, 302)
        self.assertTrue(busy[Action.STOP_EVACUATION].available)
        completed = robot_actions(
            robot,
            current(dock=ready_dock(state=303)),
            ready,
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(completed[Action.STOP_EVACUATION]),
        )
        clogged = robot_actions(
            robot,
            current(dock=ready_dock(state=351)),
            ready,
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR, reason_codes(clogged[Action.EVACUATE])
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR,
            reason_codes(clogged[Action.STOP_EVACUATION]),
        )
        missing_bin = robot_actions(
            robot,
            current(dock=ready_dock(), bin_present=False),
            ready,
        )
        self.assertIs(
            missing_bin[Action.EVACUATE].reasons[0].dock_mode,
            DockMode.BIN_MISSING,
        )
        for action in (Action.EVACUATE, Action.STOP_EVACUATION):
            self.assertEqual(
                reason_codes(missing_bin[action]), [ReasonCode.BIN_MISSING]
            )
        running = robot_actions(
            robot,
            current(dock=ready_dock(state=302), bin_present=False),
            ready,
        )
        self.assertTrue(running[Action.STOP_EVACUATION].available)

    def test_combo_bin_cleaning_rule_matches_app(self):
        combo_mode = account_robot(
            maps=3, pmaps=11, oMode=int(OperatingMode.COMBO_BIN_CLEANING)
        )
        report = robot_actions(
            combo_mode,
            current(dock=ready_dock()),
            settings(evac_allowed=True),
        )
        self.assertIs(report[Action.EVACUATE].state, ActionState.UNSUPPORTED)
        self.assertIs(
            report[Action.EVACUATE].reasons[0].code,
            ReasonCode.COMBO_BIN_CLEANING,
        )
        congo = account_robot(
            "Q012020",
            maps=3,
            pmaps=11,
            oMode=int(OperatingMode.COMBO_BIN_CLEANING),
        )
        self.assertTrue(
            robot_actions(
                congo,
                current(dock=ready_dock()),
                settings(evac_allowed=True),
            )[Action.EVACUATE].available
        )

    def test_refill_setting_and_modes(self):
        robot = account_robot(maps=3, pmaps=11)
        ready = settings(refill_allowed=True)
        self.assertTrue(
            robot_actions(robot, current(dock=ready_dock()), ready)[
                Action.REFILL
            ].available
        )
        for value, state, code in (
            (False, ActionState.UNAVAILABLE, ReasonCode.SETTING_DISABLED),
            (None, ActionState.UNKNOWN, ReasonCode.SETTING_UNKNOWN),
        ):
            with self.subTest(refill_allowed=value):
                availability = robot_actions(
                    robot,
                    current(dock=ready_dock()),
                    settings(refill_allowed=value),
                )[Action.REFILL]
                self.assertIs(availability.state, state)
                self.assertIn(code, reason_codes(availability))
        busy = robot_actions(
            robot,
            current(dock=ready_dock(frState=403)),
            ready,
        )
        self.assertIn(ReasonCode.DOCK_BUSY, reason_codes(busy[Action.REFILL]))
        self.assertTrue(busy[Action.STOP_REFILL].available)
        complete = robot_actions(
            robot,
            current(dock=ready_dock(frState=404)),
            ready,
        )
        self.assertIn(
            ReasonCode.DOCK_BUSY, reason_codes(complete[Action.REFILL])
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(complete[Action.STOP_REFILL]),
        )
        invalid = robot_actions(
            robot,
            current(dock=ready_dock(frState=449)),
            ready,
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR, reason_codes(invalid[Action.REFILL])
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR,
            reason_codes(invalid[Action.STOP_REFILL]),
        )

    def test_pad_wash_and_sluice_modes_and_invalid_pad(self):
        robot = account_robot(maps=3, pmaps=11)
        report = robot_actions(robot, current(dock=ready_dock()), settings())
        self.assertTrue(report[Action.WASH_PAD].available)
        self.assertTrue(report[Action.FLUSH_SLUICE].available)
        invalid_pad = robot_actions(
            robot,
            current(dock=ready_dock(), conditional=[234]),
            settings(),
        )
        for action in (Action.WASH_PAD, Action.FLUSH_SLUICE):
            with self.subTest(invalid_pad=action):
                self.assertIs(
                    invalid_pad[action].state, ActionState.UNAVAILABLE
                )
                self.assertIn(
                    ReasonCode.DOCK_INVALID_PAD,
                    reason_codes(invalid_pad[action]),
                )
        busy = robot_actions(
            robot, current(dock=ready_dock(pwState=602)), settings()
        )
        for action in (Action.WASH_PAD, Action.FLUSH_SLUICE):
            with self.subTest(busy=action):
                self.assertIn(ReasonCode.DOCK_BUSY, reason_codes(busy[action]))
        self.assertTrue(busy[Action.STOP_PAD_WASH].available)
        complete = robot_actions(
            robot, current(dock=ready_dock(pwState=603)), settings()
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_READY,
            reason_codes(complete[Action.WASH_PAD]),
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(complete[Action.STOP_PAD_WASH]),
        )
        error = robot_actions(
            robot, current(dock=ready_dock(pwState=655)), settings()
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR, reason_codes(error[Action.WASH_PAD])
        )
        self.assertIn(
            ReasonCode.DOCK_ERROR,
            reason_codes(error[Action.STOP_PAD_WASH]),
        )
        low_water = robot_actions(
            robot,
            current(dock=ready_dock(tankLvl=20)),
            settings(),
        )
        self.assertTrue(low_water[Action.WASH_PAD].available)

    def test_pad_dry_modes(self):
        robot = account_robot(maps=3, pmaps=11)
        ready = robot_actions(robot, current(dock=ready_dock()), settings())
        self.assertTrue(ready[Action.DRY_PAD].available)
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(ready[Action.STOP_PAD_DRY]),
        )
        drying = robot_actions(
            robot, current(dock=ready_dock(pdState=702)), settings()
        )
        self.assertIn(
            ReasonCode.DOCK_BUSY, reason_codes(drying[Action.DRY_PAD])
        )
        self.assertTrue(drying[Action.STOP_PAD_DRY].available)
        complete = robot_actions(
            robot, current(dock=ready_dock(pdState=703)), settings()
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_READY,
            reason_codes(complete[Action.DRY_PAD]),
        )
        self.assertIn(
            ReasonCode.DOCK_NOT_RUNNING,
            reason_codes(complete[Action.STOP_PAD_DRY]),
        )
        interrupted = robot_actions(
            robot, current(dock=ready_dock(pdState=704)), settings()
        )
        for action in (Action.DRY_PAD, Action.STOP_PAD_DRY):
            with self.subTest(interrupted=action):
                self.assertIn(
                    ReasonCode.DOCK_INTERRUPTED,
                    reason_codes(interrupted[action]),
                )
        error = robot_actions(
            robot, current(dock=ready_dock(pdState=755)), settings()
        )
        for action in (Action.DRY_PAD, Action.STOP_PAD_DRY):
            with self.subTest(error=action):
                self.assertIn(
                    ReasonCode.DOCK_ERROR, reason_codes(error[action])
                )

    def test_dock_capabilities_are_required_per_control(self):
        robot = account_robot(maps=3, pmaps=11)
        dock: DockFields = {
            "known": True,
            "cap": {"evac": 1},
            "state": 301,
        }
        report = robot_actions(
            robot,
            current(dock=dock),
            settings(evac_allowed=True, refill_allowed=True),
        )
        self.assertTrue(report[Action.EVACUATE].available)
        for action in (
            Action.REFILL,
            Action.WASH_PAD,
            Action.DRY_PAD,
            Action.FLUSH_SLUICE,
        ):
            with self.subTest(missing=action):
                self.assertIs(report[action].state, ActionState.UNSUPPORTED)
                self.assertIs(
                    report[action].reasons[0].source,
                    ReasonSource.CAPABILITY,
                )
        pad_only: DockFields = {
            "known": True,
            "cap": {"pw": 1},
            "state": 301,
            "pwState": 601,
        }
        report = robot_actions(robot, current(dock=pad_only), settings())
        self.assertTrue(report[Action.WASH_PAD].available)
        self.assertIs(
            report[Action.FLUSH_SLUICE].state, ActionState.UNSUPPORTED
        )
        flush: DockFields = {
            "known": True,
            "cap": {"pw": 2},
            "state": 301,
            "pwState": 601,
        }
        report = robot_actions(robot, current(dock=flush), settings())
        self.assertTrue(report[Action.WASH_PAD].available)
        self.assertTrue(report[Action.FLUSH_SLUICE].available)

    def test_dock_actions_are_unavailable_during_mission(self):
        robot = account_robot(maps=3, pmaps=11)
        report = robot_actions(
            robot,
            current(cycle="clean", phase="run", dock=ready_dock()),
            settings(evac_allowed=True, refill_allowed=True),
        )
        for action in (
            Action.EVACUATE,
            Action.REFILL,
            Action.WASH_PAD,
            Action.DRY_PAD,
            Action.FLUSH_SLUICE,
        ):
            with self.subTest(action=action):
                self.assertIs(report[action].state, ActionState.UNAVAILABLE)
                self.assertIn(
                    ReasonCode.MISSION_ACTIVE, reason_codes(report[action])
                )

    def test_child_lock_is_reported_without_blocking_app_commands(self):
        robot = account_robot(maps=3, pmaps=11, mc=2)
        current_state = current()
        unlocked = robot_actions(
            robot, current_state, settings(child_lock=False)
        )
        locked = robot_actions(robot, current_state, settings(child_lock=True))
        self.assertIs(unlocked.child_lock, False)
        self.assertIs(locked.child_lock, True)
        for action in (
            Action.START,
            Action.SPOT,
            Action.PAUSE,
            Action.RESUME,
            Action.STOP,
            Action.DOCK,
            Action.FIND,
            Action.SKIP,
            Action.START_MAPPING,
            Action.SET_CHILD_LOCK,
        ):
            with self.subTest(action=action):
                self.assertEqual(unlocked[action].state, locked[action].state)
        self.assertTrue(locked[Action.SET_CHILD_LOCK].available)
        unknown = robot_actions(robot, current_state, settings())
        self.assertIs(unknown.child_lock, None)
        self.assertIs(
            unknown[Action.SET_CHILD_LOCK].state, ActionState.UNKNOWN
        )
        self.assertIn(
            ActionReason(
                ReasonCode.CHILD_LOCK_NOT_REPORTED,
            ),
            unknown[Action.SET_CHILD_LOCK].reasons,
        )
        unsupported = robot_actions(account_robot("r980020"), current_state)
        self.assertIs(
            unsupported[Action.SET_CHILD_LOCK].state,
            ActionState.UNSUPPORTED,
        )
        unknown_model = robot_actions(account_robot("T721820"), current_state)
        self.assertIs(
            unknown_model[Action.SET_CHILD_LOCK].state,
            ActionState.UNKNOWN,
        )
        self.assertIs(
            unknown_model[Action.SET_CHILD_LOCK].reasons[0].source,
            ReasonSource.CAPABILITY,
        )

    def test_consumable_reset_availability(self):
        for item, expected_state, expected_code in (
            (part(), ActionState.AVAILABLE, None),
            (
                part(reset_by=PartResetBy.USER),
                ActionState.AVAILABLE,
                None,
            ),
            (
                part(reset_by=PartResetBy.CLOUD),
                ActionState.UNSUPPORTED,
                ReasonCode.PART_CLOUD_MANAGED,
            ),
            (
                part(reset_by="future"),
                ActionState.UNKNOWN,
                ReasonCode.PART_RESET_UNKNOWN,
            ),
            (
                part(counter=-1),
                ActionState.UNAVAILABLE,
                ReasonCode.PART_UPDATING,
            ),
        ):
            with self.subTest(reset_by=item.reset_by, counter=item.counter):
                availability = part_reset_availability(item)
                self.assertIs(availability.action, Action.RESET_PART)
                self.assertIs(availability.state, expected_state)
                if expected_code is not None:
                    self.assertIs(availability.reasons[0].code, expected_code)
                    self.assertEqual(
                        availability.reasons[0].part_id, item.part_id
                    )
        self.assertIs(part(counter=-1).health, PartHealth.UPDATING)
        robot = account_robot(maps=3, pmaps=11)
        report = robot_actions(
            robot,
            current(),
            parts=(part(counter=75), part(part_id="filter")),
        )
        self.assertIsInstance(report, RobotActions)
        self.assertEqual(
            [item.part_id for item in report.critical_parts], ["brush"]
        )
        self.assertIs(
            report.reset_part(present(report.parts[0])).state,
            ActionState.AVAILABLE,
        )
