"""Async client, common results and command inputs for iRobot Home (Classic)."""

from .account import (
    AccountInventory,
    AccountRobot,
    RobotCapabilities,
    RobotOmission,
    RobotOwnership,
    ScheduleType,
    resolve_robot,
)
from .actions import (
    Action,
    ActionAvailability,
    ActionReason,
    ActionState,
    ReasonCode,
    ReasonSource,
    RobotActions,
    part_reset_availability,
    robot_actions,
)
from .area_history import AreaHistory
from .client import ShadowRejected
from .commands import (
    Cleaning,
    MissionInitiator,
    PreparedCleaning,
    SelectionIssue,
    SelectionIssueKind,
    StaleSelectionError,
    prepare_cleaning,
)
from .controls import Control, RobotPreferences
from .docks import DockControl, DockStatus
from .estimates import CleaningPreview
from .exceptions import (
    AmbiguousTargetError,
    CloudResponseError,
    RoombaCloudAuthError,
    RoombaCloudConnectionError,
    RoombaCloudError,
    RoombaCloudServiceError,
)
from .favorites import Favorite, FavoriteDraft, prepare_favorite
from .geometry import MapFloor, MapGeometry, MapRunLayers
from .household_history import (
    HouseholdHistory,
    HouseholdHistoryFailure,
    HouseholdMission,
)
from .households import Household, ScheduledDoNotDisturb, ScheduledSmartClean
from .jobs import CurrentJob, JobOptions, JobTargetOptions
from .lights import ChargingLightPattern
from .login import AppInfo, GigyaIdentity
from .maintenance import MaintenanceAlert, MaintenancePart, PartLife
from .map_differences import compare_map_revisions
from .maps import (
    MapVersion,
    Room,
    RoomType,
    SmartMap,
    Zone,
    resolve_floor,
    resolve_room,
    resolve_zone,
)
from .mission_history_summary import (
    MissionHistorySummary,
    summarize_missions_by_day,
)
from .mission_maps import (
    MissedArea,
    MissionMap,
    MissionMapAssociation,
    MissionMapKind,
    MissionMapRevision,
    MissionMapRoute,
    MissionRunMap,
    RenderedMissionMap,
    join_mission_run,
)
from .missions import (
    IntervalKind,
    Mission,
    MissionMatch,
    MissionOutcome,
    MissionTimeline,
    RoomVisit,
    VisitStatus,
    ZoneVisit,
    join_mission_details,
)
from .modes import ObstacleAvoidance, ObstacleSensitivity, OperatingMode
from .notifications import Notification
from .pads import PadWetness, PassOverlap
from .preferences import CleaningPasses, CleaningPreferences, VacuumPower
from .profiles import SuctionLevel
from .roomba import RobotUpdate, RoombaCloudClient
from .schedules import (
    ScheduledAreas,
    ScheduledCleaning,
    ScheduledStart,
    ScheduleEntry,
    prepare_scheduled_cleaning,
)
from .shadows import (
    BinDetection,
    BinType,
    CurrentState,
    RobotLifetime,
    RobotSchedule,
    RobotServices,
    RobotSettings,
    StateSource,
    match_mission_history,
)
from .teaming import TeamingConfiguration, TeamingType
from .voices import RobotVoice

__all__ = [
    "AccountInventory",
    "AccountRobot",
    "Action",
    "ActionAvailability",
    "ActionReason",
    "ActionState",
    "AmbiguousTargetError",
    "AppInfo",
    "AreaHistory",
    "BinDetection",
    "BinType",
    "ChargingLightPattern",
    "Cleaning",
    "CleaningPasses",
    "CleaningPreferences",
    "CleaningPreview",
    "CloudResponseError",
    "Control",
    "CurrentJob",
    "CurrentState",
    "DockControl",
    "DockStatus",
    "Favorite",
    "FavoriteDraft",
    "GigyaIdentity",
    "Household",
    "HouseholdHistory",
    "HouseholdHistoryFailure",
    "HouseholdMission",
    "IntervalKind",
    "JobOptions",
    "JobTargetOptions",
    "MaintenanceAlert",
    "MaintenancePart",
    "MapFloor",
    "MapGeometry",
    "MapRunLayers",
    "MapVersion",
    "MissedArea",
    "Mission",
    "MissionHistorySummary",
    "MissionInitiator",
    "MissionMap",
    "MissionMapAssociation",
    "MissionMapKind",
    "MissionMapRevision",
    "MissionMapRoute",
    "MissionMatch",
    "MissionOutcome",
    "MissionRunMap",
    "MissionTimeline",
    "Notification",
    "ObstacleAvoidance",
    "ObstacleSensitivity",
    "OperatingMode",
    "PadWetness",
    "PartLife",
    "PassOverlap",
    "PreparedCleaning",
    "ReasonCode",
    "ReasonSource",
    "RenderedMissionMap",
    "RobotActions",
    "RobotCapabilities",
    "RobotLifetime",
    "RobotOmission",
    "RobotOwnership",
    "RobotPreferences",
    "RobotSchedule",
    "RobotServices",
    "RobotSettings",
    "RobotUpdate",
    "RobotVoice",
    "Room",
    "RoomType",
    "RoomVisit",
    "RoombaCloudAuthError",
    "RoombaCloudClient",
    "RoombaCloudConnectionError",
    "RoombaCloudError",
    "RoombaCloudServiceError",
    "ScheduleEntry",
    "ScheduleType",
    "ScheduledAreas",
    "ScheduledCleaning",
    "ScheduledDoNotDisturb",
    "ScheduledSmartClean",
    "ScheduledStart",
    "SelectionIssue",
    "SelectionIssueKind",
    "ShadowRejected",
    "SmartMap",
    "StaleSelectionError",
    "StateSource",
    "SuctionLevel",
    "TeamingConfiguration",
    "TeamingType",
    "VacuumPower",
    "VisitStatus",
    "Zone",
    "ZoneVisit",
    "compare_map_revisions",
    "join_mission_details",
    "join_mission_run",
    "match_mission_history",
    "part_reset_availability",
    "prepare_cleaning",
    "prepare_favorite",
    "prepare_scheduled_cleaning",
    "resolve_floor",
    "resolve_robot",
    "resolve_room",
    "resolve_zone",
    "robot_actions",
    "summarize_missions_by_day",
]
