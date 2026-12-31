"""Prepared selection checks against current Classic map records."""

import unittest
from typing import TypedDict, Unpack

from roombapy_cloud import (
    Cleaning,
    OperatingMode,
    SelectionIssue,
    SelectionIssueKind,
    prepare_cleaning,
)
from roombapy_cloud.account import (
    AccountRobot,
    CapabilityFields,
    parse_account_robots,
)
from roombapy_cloud.commands import AreaType, PreparedCleaning
from roombapy_cloud.maps import (
    AreaObstacleAvoidance,
    AreaPolicy,
    MapRecord,
    MapVersion,
    parse_smart_maps,
)
from tests.assertions import present

_BASE_POLICY = AreaPolicy(
    AreaObstacleAvoidance.DOCKS_ONLY,
    OperatingMode.MOPPING,
    OperatingMode.VACUUMING,
)


def account_robot(**cap: Unpack[CapabilityFields]) -> AccountRobot:
    (robot,) = parse_account_robots(
        {
            "robots": {
                "unit": {
                    "sku": "i710020",
                    "password": "dummy",
                    "cap": cap,
                }
            }
        }
    )
    return robot


class _PolicyFields(TypedDict):
    odoa_mode: int
    disabled_operating_modes: int
    override_operating_modes: int


def policy_fields(policy: AreaPolicy) -> _PolicyFields:
    odoa = policy.obstacle_avoidance
    return {
        "odoa_mode": (
            odoa.value if isinstance(odoa, AreaObstacleAvoidance) else odoa
        ),
        "disabled_operating_modes": int(policy.disabled_modes),
        "override_operating_modes": int(policy.override_modes),
    }


def map_record() -> MapRecord:
    return {
        "pmap_id": "floor",
        "active_pmapv_id": "active",
        "user_pmapv_id": "edit",
        "active_pmapv_details": {
            "regions": [
                {
                    "id": "3",
                    "name": "Kitchen",
                    "policies": policy_fields(_BASE_POLICY),
                },
                {"id": "4", "name": "Hall"},
            ],
            "zones": [{"id": "3", "name": "Table"}],
        },
    }


def prepared_selection() -> tuple[AccountRobot, PreparedCleaning]:
    robot = account_robot(maps=3, pmaps=5, multiPass=2)
    (floor,) = parse_smart_maps([map_record()], robot_id=robot.robot_id)
    return robot, prepare_cleaning(
        Cleaning.for_areas(
            robot,
            [floor.room("Kitchen"), floor.zone("Table")],
            ordered=True,
        )
    )


def issues_for(
    records: list[MapRecord],
) -> tuple[SelectionIssue, ...]:
    robot, selection = prepared_selection()
    current = parse_smart_maps(records, robot_id=robot.robot_id)
    return selection.selection_issues(current)


class SelectionMapCheckTests(unittest.TestCase):
    def test_matching_current_map_reports_no_issues(self) -> None:
        self.assertEqual(issues_for([map_record()]), ())

    def test_missing_map_reports_map_id(self) -> None:
        self.assertEqual(
            issues_for([]),
            (SelectionIssue(SelectionIssueKind.MAP_MISSING, "floor"),),
        )

    def test_replaced_revision_reports_both_identities(self) -> None:
        replaced = map_record()
        replaced["active_pmapv_id"] = "new-active"
        replaced["user_pmapv_id"] = "new-edit"
        self.assertEqual(
            issues_for([replaced]),
            (
                SelectionIssue(
                    SelectionIssueKind.REVISION_CHANGED,
                    "floor",
                    selected_version=MapVersion("floor", "active"),
                    current_version=MapVersion("floor", "new-active"),
                    selected_user_map_version_id="edit",
                    current_user_map_version_id="new-edit",
                ),
            ),
        )
        user_changed = map_record()
        user_changed["user_pmapv_id"] = "new-edit"
        self.assertEqual(
            issues_for([user_changed]),
            (
                SelectionIssue(
                    SelectionIssueKind.REVISION_CHANGED,
                    "floor",
                    selected_version=MapVersion("floor", "active"),
                    current_version=MapVersion("floor", "active"),
                    selected_user_map_version_id="edit",
                    current_user_map_version_id="new-edit",
                ),
            ),
        )

    def test_deleted_room_and_zone_are_reported(self) -> None:
        deleted = map_record()
        deleted_details = present(deleted.get("active_pmapv_details"))
        deleted_details["regions"] = []
        deleted_details["zones"] = []
        self.assertEqual(
            issues_for([deleted]),
            (
                SelectionIssue(
                    SelectionIssueKind.AREA_MISSING,
                    "floor",
                    area_type=AreaType.ROOM,
                    area_id="3",
                    area_name="Kitchen",
                ),
                SelectionIssue(
                    SelectionIssueKind.AREA_MISSING,
                    "floor",
                    area_type=AreaType.ZONE,
                    area_id="3",
                    area_name="Table",
                ),
            ),
        )

    def test_changed_removed_and_added_policies_are_reported(self) -> None:
        changed = AreaPolicy(
            AreaObstacleAvoidance.DOCKS_ONLY,
            OperatingMode.MOPPING,
            OperatingMode.MOPPING,
        )
        changed_record = map_record()
        changed_regions = present(
            present(changed_record.get("active_pmapv_details")).get("regions")
        )
        changed_regions[0]["policies"] = policy_fields(changed)
        self.assertEqual(
            issues_for([changed_record]),
            (
                SelectionIssue(
                    SelectionIssueKind.POLICY_CHANGED,
                    "floor",
                    area_type=AreaType.ROOM,
                    area_id="3",
                    area_name="Kitchen",
                    selected_policy=_BASE_POLICY,
                    current_policy=changed,
                ),
            ),
        )
        removed_record = map_record()
        removed_regions = present(
            present(removed_record.get("active_pmapv_details")).get("regions")
        )
        del removed_regions[0]["policies"]
        self.assertEqual(
            issues_for([removed_record]),
            (
                SelectionIssue(
                    SelectionIssueKind.POLICY_CHANGED,
                    "floor",
                    area_type=AreaType.ROOM,
                    area_id="3",
                    area_name="Kitchen",
                    selected_policy=_BASE_POLICY,
                    current_policy=None,
                ),
            ),
        )
        robot = account_robot(maps=3, pmaps=5, multiPass=2)
        bare_record = map_record()
        bare_regions = present(
            present(bare_record.get("active_pmapv_details")).get("regions")
        )
        del bare_regions[0]["policies"]
        (bare_floor,) = parse_smart_maps(
            [bare_record], robot_id=robot.robot_id
        )
        bare = prepare_cleaning(
            Cleaning.for_areas(robot, [bare_floor.room("Kitchen")])
        )
        current = parse_smart_maps([map_record()], robot_id=robot.robot_id)
        self.assertEqual(
            bare.selection_issues(current),
            (
                SelectionIssue(
                    SelectionIssueKind.POLICY_CHANGED,
                    "floor",
                    area_type=AreaType.ROOM,
                    area_id="3",
                    area_name="Kitchen",
                    selected_policy=None,
                    current_policy=_BASE_POLICY,
                ),
            ),
        )

    def test_whole_home_has_no_map_issues(self) -> None:
        robot = account_robot(maps=3, pmaps=5, multiPass=2)
        prepared = prepare_cleaning(Cleaning.for_home(robot))
        self.assertEqual(prepared.selection_issues([]), ())
