"""Action availability from Classic robot state, capabilities and map policies."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Self, override

from .account import AccountRobot
from .commands import PreparedCleaning
from .docks import DockControl, DockMode, DockState, DockStatus
from .maintenance import PartHealth, PartLife
from .maps import Room
from .modes import MissionCycle, MissionPhase, OperatingMode
from .readiness import ReadinessReason
from .shadows import CurrentState, MissionStatus, RobotSettings
from .sku import SkuType


class ActionState(StrEnum):
    """Availability outcome.

    ``UNSUPPORTED`` is a capability or model limitation. ``UNAVAILABLE`` is
    blocked by reported state, readiness, a setting, a map policy or a dock
    condition. ``UNKNOWN`` means a required report is absent. An unsupported
    limitation outranks temporary reasons in the resulting state.
    """

    AVAILABLE = "available"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class Action(StrEnum):
    START = "start"
    SPOT = "spot"
    PAUSE = "pause"
    RESUME = "resume"
    STOP = "stop"
    DOCK = "dock"
    FIND = "find"
    SKIP = "skip"
    START_MAPPING = "start_mapping"
    EVACUATE = "evacuate"
    STOP_EVACUATION = "stop_evacuation"
    REFILL = "refill"
    STOP_REFILL = "stop_refill"
    WASH_PAD = "wash_pad"
    STOP_PAD_WASH = "stop_pad_wash"
    DRY_PAD = "dry_pad"
    STOP_PAD_DRY = "stop_pad_dry"
    FLUSH_SLUICE = "flush_sluice"
    SET_CHILD_LOCK = "set_child_lock"
    RESET_PART = "reset_part"


class ReasonSource(StrEnum):
    CAPABILITY = "capability"
    MISSION = "mission"
    DOCK = "dock"
    REGION_POLICY = "region_policy"
    CHILD_LOCK = "child_lock"
    READINESS = "readiness"
    CONSUMABLE = "consumable"
    SETTING = "setting"


class ReasonCode(StrEnum):
    source: ReasonSource
    state: ActionState

    def __new__(
        cls,
        value: str,
        source: ReasonSource,
        state: ActionState = ActionState.UNAVAILABLE,
    ) -> Self:
        code = str.__new__(cls, value)
        code._value_ = value
        code.source = source
        code.state = state
        return code

    CAPABILITY_UNSUPPORTED = (
        "capability_unsupported",
        ReasonSource.CAPABILITY,
        ActionState.UNSUPPORTED,
    )
    CAPABILITY_UNKNOWN = (
        "capability_unknown",
        ReasonSource.CAPABILITY,
        ActionState.UNKNOWN,
    )
    COMBO_BIN_CLEANING = (
        "combo_bin_cleaning",
        ReasonSource.CAPABILITY,
        ActionState.UNSUPPORTED,
    )
    MISSION_ACTIVE = "mission_active", ReasonSource.MISSION
    MISSION_NOT_ACTIVE = "mission_not_active", ReasonSource.MISSION
    MISSION_NOT_CLEANING = "mission_not_cleaning", ReasonSource.MISSION
    MISSION_RUNNING = "mission_running", ReasonSource.MISSION
    MISSION_PAUSED = "mission_paused", ReasonSource.MISSION
    MISSION_CHARGING = "mission_charging", ReasonSource.MISSION
    MISSION_RETURNING = "mission_returning", ReasonSource.MISSION
    MISSION_FAULT = "mission_fault", ReasonSource.MISSION
    MISSION_STATE_UNKNOWN = (
        "mission_state_unknown",
        ReasonSource.MISSION,
        ActionState.UNKNOWN,
    )
    ROBOT_ON_DOCK = "robot_on_dock", ReasonSource.MISSION
    READINESS_REFUSES = "readiness_refuses", ReasonSource.READINESS
    CONDITIONAL_READINESS_REFUSES = (
        "conditional_readiness_refuses",
        ReasonSource.READINESS,
    )
    BIN_FULL = "bin_full", ReasonSource.CONSUMABLE
    BIN_MISSING = "bin_missing", ReasonSource.CONSUMABLE
    TANK_LOW = "tank_low", ReasonSource.CONSUMABLE
    SETTING_DISABLED = "setting_disabled", ReasonSource.SETTING
    SETTING_UNKNOWN = (
        "setting_unknown",
        ReasonSource.SETTING,
        ActionState.UNKNOWN,
    )
    DOCK_ERROR = "dock_error", ReasonSource.DOCK
    DOCK_BUSY = "dock_busy", ReasonSource.DOCK
    DOCK_NOT_RUNNING = "dock_not_running", ReasonSource.DOCK
    DOCK_NOT_READY = "dock_not_ready", ReasonSource.DOCK
    DOCK_STATE_UNKNOWN = (
        "dock_state_unknown",
        ReasonSource.DOCK,
        ActionState.UNKNOWN,
    )
    DOCK_INVALID_PAD = "dock_invalid_pad", ReasonSource.DOCK
    DOCK_INTERRUPTED = "dock_interrupted", ReasonSource.DOCK
    REGION_POLICY_BLOCKS_MODE = (
        "region_policy_blocks_mode",
        ReasonSource.REGION_POLICY,
    )
    CHILD_LOCK_NOT_REPORTED = (
        "child_lock_not_reported",
        ReasonSource.CHILD_LOCK,
        ActionState.UNKNOWN,
    )
    PART_UPDATING = "part_updating", ReasonSource.CONSUMABLE
    PART_CLOUD_MANAGED = (
        "part_cloud_managed",
        ReasonSource.CONSUMABLE,
        ActionState.UNSUPPORTED,
    )
    PART_RESET_UNKNOWN = (
        "part_reset_unknown",
        ReasonSource.CONSUMABLE,
        ActionState.UNKNOWN,
    )


@dataclass(frozen=True, slots=True)
class ActionReason:
    """One concrete cause for an action state."""

    code: ReasonCode
    capability: str | None = None
    readiness: ReadinessReason | None = None
    conditional_readiness: tuple[ReadinessReason, ...] = ()
    setting: str | None = None
    dock_mode: DockMode | None = None
    dock_state: DockState | int | None = None
    area_id: str | None = field(default=None, repr=False)
    part_id: str | None = None

    @property
    def source(self) -> ReasonSource:
        return self.code.source

    @property
    def state(self) -> ActionState:
        return self.code.state


@dataclass(frozen=True, slots=True)
class ActionAvailability:
    action: Action
    state: ActionState
    reasons: tuple[ActionReason, ...] = ()

    @property
    def available(self) -> bool:
        return self.state is ActionState.AVAILABLE


@dataclass(frozen=True, slots=True)
class RobotActions:
    """Action availability for one robot snapshot.

    ``state`` and ``settings`` retain the snapshots used for these decisions.
    ``actions`` covers robot commands and dock controls. ``child_lock`` is
    reported separately because Classic's child lock only locks the physical
    button; it does not disable commands sent from the app. ``parts`` retains
    supplied counters, and ``reset_part`` reports reset eligibility for one
    counter belonging to this robot.
    """

    robot_id: str = field(repr=False)
    actions: MappingProxyType[Action, ActionAvailability]
    state: CurrentState | None = field(repr=False)
    settings: RobotSettings | None = field(repr=False)
    parts: tuple[PartLife, ...] = ()

    @override
    def __repr__(self) -> str:
        return (
            f"RobotActions(available={self.available!r}, "
            f"child_lock={self.child_lock}, parts={len(self.parts)})"
        )

    @property
    def child_lock(self) -> bool | None:
        return None if self.settings is None else self.settings.child_lock

    def __getitem__(self, action: Action) -> ActionAvailability:
        return self.actions[action]

    @property
    def available(self) -> tuple[Action, ...]:
        return tuple(
            action
            for action, availability in self.actions.items()
            if availability.available
        )

    @property
    def critical_parts(self) -> tuple[PartLife, ...]:
        return tuple(part for part in self.parts if part.is_critical)

    def reset_part(self, part: PartLife) -> ActionAvailability:
        """Return reset availability for a counter belonging to this robot."""
        if part.robot_id != self.robot_id:
            raise ValueError("Part counter belongs to another robot")
        return part_reset_availability(part)


def part_reset_availability(part: PartLife) -> ActionAvailability:
    """Report whether a Classic consumable counter can be reset by the app.

    A counter reported as ``-1`` is still updating and cannot be reset.
    Cloud-managed counters cannot be reset by the user. An unrecognized
    ``reset_by`` value leaves reset ownership unknown.
    """
    if part.health is PartHealth.UPDATING:
        code = ReasonCode.PART_UPDATING
    elif part.user_resettable is False:
        code = ReasonCode.PART_CLOUD_MANAGED
    elif part.user_resettable is None:
        code = ReasonCode.PART_RESET_UNKNOWN
    else:
        return ActionAvailability(Action.RESET_PART, ActionState.AVAILABLE)
    return ActionAvailability(
        Action.RESET_PART,
        code.state,
        (ActionReason(code, part_id=part.part_id),),
    )


_DOCK_ACTIONS: dict[Action, tuple[DockControl, str]] = {
    Action.EVACUATE: (DockControl.EVACUATE, "dock.evac"),
    Action.STOP_EVACUATION: (DockControl.STOP_EVACUATION, "dock.evac"),
    Action.REFILL: (DockControl.REFILL, "dock.fr"),
    Action.STOP_REFILL: (DockControl.STOP_REFILL, "dock.fr"),
    Action.WASH_PAD: (DockControl.WASH_PAD, "dock.pw"),
    Action.STOP_PAD_WASH: (DockControl.STOP_PAD_WASH, "dock.pw"),
    Action.DRY_PAD: (DockControl.DRY_PAD, "dock.pd"),
    Action.STOP_PAD_DRY: (DockControl.STOP_PAD_DRY, "dock.pd"),
    Action.FLUSH_SLUICE: (DockControl.FLUSH_SLUICE, "dock.flush_sluice"),
}
_STOP_DOCK_ACTIONS = frozenset(
    {
        Action.STOP_EVACUATION,
        Action.STOP_REFILL,
        Action.STOP_PAD_WASH,
        Action.STOP_PAD_DRY,
    }
)
_START_DOCK_ACTIONS = frozenset(_DOCK_ACTIONS) - _STOP_DOCK_ACTIONS
_READY_PAD_MODES = frozenset(
    {
        DockMode.READY,
        DockMode.READY_LOW_WATER,
        DockMode.READY_GREY_WATER_HIGH,
    }
)
_PAD_ACTIVE_MODES = frozenset(
    {
        DockMode.IN_PROGRESS,
        DockMode.WETTING,
        DockMode.FLUSHING,
    }
)
_DRY_INTERRUPTED_MODES = frozenset(
    {
        DockMode.INTERRUPTED_BY_ROBOT,
        DockMode.INTERRUPTED_BY_MISSION,
        DockMode.INTERRUPTED_BY_USER,
    }
)
_READY_TYPES = frozenset({SkuType.CONGO_VACUUM, SkuType.CONGO_COMBO})


def _result(action: Action, issues: list[ActionReason]) -> ActionAvailability:
    if not issues:
        return ActionAvailability(action, ActionState.AVAILABLE)
    states = {reason.state for reason in issues}
    if ActionState.UNSUPPORTED in states:
        state = ActionState.UNSUPPORTED
    elif ActionState.UNAVAILABLE in states:
        state = ActionState.UNAVAILABLE
    else:
        state = ActionState.UNKNOWN
    return ActionAvailability(action, state, tuple(issues))


def _capability(
    issues: list[ActionReason], supported: bool | None, label: str
) -> None:
    if supported is False:
        issues.append(
            ActionReason(ReasonCode.CAPABILITY_UNSUPPORTED, capability=label)
        )
    elif supported is None:
        issues.append(
            ActionReason(ReasonCode.CAPABILITY_UNKNOWN, capability=label)
        )


def _mission(
    state: CurrentState | None, issues: list[ActionReason]
) -> MissionStatus | None:
    if state is None or state.mission is None:
        issues.append(ActionReason(ReasonCode.MISSION_STATE_UNKNOWN))
        return None
    mission = state.mission
    if not mission.known:
        issues.append(ActionReason(ReasonCode.MISSION_STATE_UNKNOWN))
        return None
    return mission


_CONSUMABLE_REASONS = {
    ReadinessReason.BIN_FULL: ReasonCode.BIN_FULL,
    ReadinessReason.BIN_MISSING: ReasonCode.BIN_MISSING,
    ReadinessReason.TANK_LOW: ReasonCode.TANK_LOW,
}


def _cleaning_policy_issues(
    robot: AccountRobot,
    cleaning: PreparedCleaning,
    issues: list[ActionReason],
) -> None:
    smart_map = cleaning.smart_map
    if smart_map is None:
        return
    parameters = cleaning.command.parameters
    overall_mode = parameters.operating_mode if parameters else None
    for area in cleaning.areas:
        if isinstance(area, Room):
            policies = smart_map.room_policies
        else:
            policies = smart_map.zone_policies
        if policies is None:
            continue
        policy = policies.get(area.area_id)
        if policy is None:
            continue
        mode = (
            area.preferences.operating_mode
            if area.preferences is not None
            and area.preferences.operating_mode is not None
            else overall_mode
        )
        if mode is None:
            vacuum = robot.supports_vacuuming
            mopping = robot.supports_mopping
            if vacuum and not mopping:
                mode = OperatingMode.VACUUMING
            elif mopping and not vacuum:
                mode = OperatingMode.MOPPING
        if mode is None:
            continue
        blocked = bool(
            (mode & OperatingMode.VACUUMING and not policy.vacuuming_allowed)
            or (mode & OperatingMode.MOPPING and not policy.mopping_allowed)
        )
        if blocked:
            issues.append(
                ActionReason(
                    ReasonCode.REGION_POLICY_BLOCKS_MODE, area_id=area.area_id
                )
            )


def _start_issues(
    robot: AccountRobot,
    state: CurrentState | None,
    cleaning: PreparedCleaning | None,
    conditional: tuple[ReadinessReason, ...] | None,
    issues: list[ActionReason],
) -> None:
    mission = _mission(state, issues)
    if mission is None:
        return
    if mission.cycle is not MissionCycle.NONE:
        issues.append(ActionReason(ReasonCode.MISSION_ACTIVE))
    reason = mission.readiness
    if reason is not ReadinessReason.NONE:
        code = _CONSUMABLE_REASONS.get(reason, ReasonCode.READINESS_REFUSES)
        issues.append(ActionReason(code, readiness=reason))
    if conditional:
        issues.append(
            ActionReason(
                ReasonCode.CONDITIONAL_READINESS_REFUSES,
                conditional_readiness=conditional,
            )
        )
        issues.extend(
            ActionReason(_CONSUMABLE_REASONS[reason], readiness=reason)
            for reason in conditional
            if reason in _CONSUMABLE_REASONS
        )
    # Classic permits a new start from an idle fault only with a positive error.
    if not issues and mission.error_code <= 0 and mission.fault is not None:
        issues.append(ActionReason(ReasonCode.MISSION_FAULT))
    if cleaning is not None:
        _cleaning_policy_issues(robot, cleaning, issues)


def _spot_dock_issues(
    state: CurrentState | None, issues: list[ActionReason]
) -> None:
    mission = _mission(state, issues)
    if mission is None:
        return
    # Both SPOT and DOCK are refused as RobotOnDock when isCharging is true.
    if mission.phase is MissionPhase.CHARGING:
        issues.append(ActionReason(ReasonCode.ROBOT_ON_DOCK))


def _resume_issues(
    state: CurrentState | None, issues: list[ActionReason]
) -> None:
    mission = _mission(state, issues)
    if mission is None:
        return
    if not mission.cleaning:
        issues.append(ActionReason(ReasonCode.MISSION_NOT_ACTIVE))
        return
    if mission.paused or mission.charging:
        return
    if mission.phase is MissionPhase.STUCK:
        code = ReasonCode.MISSION_FAULT
    elif mission.running:
        code = ReasonCode.MISSION_RUNNING
    else:
        code = ReasonCode.MISSION_RETURNING
    issues.append(ActionReason(code))


def _stop_issues(
    state: CurrentState | None, issues: list[ActionReason]
) -> None:
    mission = _mission(state, issues)
    if mission is None:
        return
    if not mission.active:
        issues.append(ActionReason(ReasonCode.MISSION_NOT_ACTIVE))


def _cleaning_phase_issues(
    action: Action, state: CurrentState | None, issues: list[ActionReason]
) -> None:
    mission = _mission(state, issues)
    if mission is None:
        return
    if not mission.cleaning:
        code = (
            ReasonCode.MISSION_NOT_CLEANING
            if action is Action.SKIP
            else ReasonCode.MISSION_NOT_ACTIVE
        )
        issues.append(ActionReason(code))
        return
    if mission.running or (action is Action.PAUSE and mission.returning):
        return
    if mission.paused:
        code = ReasonCode.MISSION_PAUSED
    elif mission.charging:
        code = ReasonCode.MISSION_CHARGING
    elif mission.phase is MissionPhase.STUCK:
        code = ReasonCode.MISSION_FAULT
    elif mission.returning:
        code = ReasonCode.MISSION_RETURNING
    else:
        issues.append(ActionReason(ReasonCode.MISSION_STATE_UNKNOWN))
        return
    issues.append(ActionReason(code))


def _setting(
    issues: list[ActionReason], value: bool | None, label: str
) -> None:
    if value is False:
        issues.append(ActionReason(ReasonCode.SETTING_DISABLED, setting=label))
    elif value is None:
        issues.append(ActionReason(ReasonCode.SETTING_UNKNOWN, setting=label))


def _dock_action(
    action: Action,
    robot: AccountRobot,
    state: CurrentState | None,
    settings: RobotSettings | None,
    *,
    invalid_pad: bool,
) -> ActionAvailability:
    control, capability = _DOCK_ACTIONS[action]
    issues: list[ActionReason] = []
    if state is None:
        issues.append(ActionReason(ReasonCode.DOCK_STATE_UNKNOWN))
        return _result(action, issues)
    if action in _START_DOCK_ACTIONS:
        mission = state.mission
        if mission is not None and not mission.known:
            issues.append(ActionReason(ReasonCode.MISSION_STATE_UNKNOWN))
        elif mission is not None and mission.active:
            # Ready-state dock buttons are not offered while a mission is
            # active; the Cleaning status content does not expose them.
            issues.append(ActionReason(ReasonCode.MISSION_ACTIVE))
    dock = state.dock
    if dock is None:
        issues.append(ActionReason(ReasonCode.DOCK_STATE_UNKNOWN))
        return _result(action, issues)
    if dock.known is False:
        issues.append(
            ActionReason(ReasonCode.CAPABILITY_UNSUPPORTED, capability="dock")
        )
        return _result(action, issues)
    if dock.known is not True:
        issues.append(ActionReason(ReasonCode.DOCK_STATE_UNKNOWN))
        return _result(action, issues)
    supported = dock.supported_commands
    if supported is None or control not in supported:
        issues.append(
            ActionReason(
                ReasonCode.CAPABILITY_UNSUPPORTED, capability=capability
            )
        )
        return _result(action, issues)

    if action is Action.EVACUATE:
        _setting(
            issues,
            None if settings is None else settings.evacuation_allowed,
            "evacAllowed",
        )
        modes = robot.capabilities.operating_modes
        if (
            modes is not None
            and OperatingMode.COMBO_BIN_CLEANING in modes
            and robot.sku_type not in _READY_TYPES
        ):
            issues.append(
                ActionReason(
                    ReasonCode.COMBO_BIN_CLEANING,
                    capability="combo_bin_cleaning",
                )
            )
    elif action is Action.REFILL:
        _setting(
            issues,
            None if settings is None else settings.refill_allowed,
            "frAllowed",
        )

    reason = _dock_reason(action, dock, invalid_pad=invalid_pad)
    if reason is not None:
        issues.append(reason)
    return _result(action, issues)


def _dock_reason(
    action: Action, dock: DockStatus, *, invalid_pad: bool
) -> ActionReason | None:
    raw = dock.function_state(_DOCK_ACTIONS[action][0])
    if action in (Action.EVACUATE, Action.STOP_EVACUATION):
        mode, unknown = dock.evacuation_mode, DockState.UNKNOWN
    elif action in (Action.REFILL, Action.STOP_REFILL):
        mode, unknown = dock.refill_mode, DockState.REFILL_UNKNOWN
    elif action in (Action.DRY_PAD, Action.STOP_PAD_DRY):
        mode, unknown = dock.pad_dry_mode, DockState.DRY_UNKNOWN
    else:
        mode, unknown = dock.pad_wash_mode, DockState.WASH_UNKNOWN

    if action is Action.STOP_EVACUATION and raw == DockState.EVACUATING:
        return None
    if mode is DockMode.BIN_MISSING:
        code = ReasonCode.BIN_MISSING
    elif mode in (DockMode.BAG_FULL, DockMode.CLOGGED):
        code = ReasonCode.DOCK_ERROR
    elif action in (
        Action.STOP_EVACUATION,
        Action.STOP_REFILL,
        Action.STOP_PAD_WASH,
    ):
        if raw is None:
            return ActionReason(ReasonCode.DOCK_STATE_UNKNOWN)
        if action is Action.STOP_REFILL:
            if raw in (DockState.REFILL_STARTED, DockState.REFILLING):
                return None
            error = 449 <= raw < 551
        else:
            if action is Action.STOP_PAD_WASH and raw in (
                DockState.WASHING,
                DockState.WETTING,
                DockState.FLUSHING,
            ):
                return None
            error = mode is DockMode.ERROR
        code = ReasonCode.DOCK_ERROR if error else ReasonCode.DOCK_NOT_RUNNING
    elif mode is None:
        code = (
            ReasonCode.DOCK_STATE_UNKNOWN
            if raw is None or raw == unknown
            else ReasonCode.DOCK_NOT_READY
        )
    elif mode is DockMode.ERROR:
        code = ReasonCode.DOCK_ERROR
    elif action is Action.EVACUATE:
        if mode is DockMode.READY:
            return None
        if mode in (
            DockMode.STARTING,
            DockMode.IN_PROGRESS,
            DockMode.COMPLETE,
        ):
            code = ReasonCode.DOCK_BUSY
        else:
            code = ReasonCode.DOCK_NOT_READY
    elif action is Action.REFILL:
        if mode in (DockMode.READY, DockMode.READY_LOW_WATER):
            return None
        code = (
            ReasonCode.DOCK_BUSY
            if mode in (DockMode.STARTING, DockMode.IN_PROGRESS)
            else ReasonCode.DOCK_NOT_READY
        )
    elif action in (Action.WASH_PAD, Action.FLUSH_SLUICE):
        if mode in _READY_PAD_MODES:
            if not invalid_pad:
                return None
            return ActionReason(
                ReasonCode.DOCK_INVALID_PAD,
                readiness=ReadinessReason.INVALID_PAD,
                dock_mode=mode,
                dock_state=raw,
            )
        code = (
            ReasonCode.DOCK_BUSY
            if mode in _PAD_ACTIVE_MODES
            else ReasonCode.DOCK_NOT_READY
        )
    elif mode in _DRY_INTERRUPTED_MODES:
        code = ReasonCode.DOCK_INTERRUPTED
    elif action is Action.DRY_PAD:
        if mode is DockMode.READY:
            return None
        code = (
            ReasonCode.DOCK_BUSY
            if mode is DockMode.IN_PROGRESS
            else ReasonCode.DOCK_NOT_READY
        )
    else:
        if mode is DockMode.IN_PROGRESS:
            return None
        code = ReasonCode.DOCK_NOT_RUNNING
    return ActionReason(code, dock_mode=mode, dock_state=raw)


def _child_lock_availability(
    robot: AccountRobot, settings: RobotSettings | None
) -> ActionAvailability:
    issues: list[ActionReason] = []
    profile = robot.product_profile
    if profile is not None and not profile.has_child_lock_setting:
        issues.append(
            ActionReason(
                ReasonCode.CAPABILITY_UNSUPPORTED, capability="child_lock"
            )
        )
    elif settings is None or settings.child_lock is None:
        if profile is None:
            issues.append(
                ActionReason(
                    ReasonCode.CAPABILITY_UNKNOWN, capability="child_lock"
                )
            )
        else:
            issues.append(ActionReason(ReasonCode.CHILD_LOCK_NOT_REPORTED))
    return _result(Action.SET_CHILD_LOCK, issues)


def robot_actions(
    robot: AccountRobot,
    state: CurrentState | None = None,
    settings: RobotSettings | None = None,
    *,
    cleaning: PreparedCleaning | None = None,
    parts: Iterable[PartLife] = (),
) -> RobotActions:
    """Report every supported action's availability and blocking reasons.

    Capabilities, raw mission type and phase, readiness, optional prepared
    cleaning policies, dock state, child-lock setting support and consumable
    counters determine each state. Child lock is reported but does not block
    app commands. Pass a prepared cleaning to include its map policies and
    consumable counters for per-part reset checks.
    """
    if state is not None and state.robot_id not in (None, robot.robot_id):
        raise ValueError("State belongs to another robot")
    if settings is not None and settings.robot_id not in (
        None,
        robot.robot_id,
    ):
        raise ValueError("Settings belong to another robot")
    if cleaning is not None and cleaning.robot.robot_id != robot.robot_id:
        raise ValueError("Cleaning selection belongs to another robot")
    consumables = tuple(parts)
    if any(part.robot_id != robot.robot_id for part in consumables):
        raise ValueError("Part counter belongs to another robot")

    conditional = (
        state.mission.conditional_readiness
        if state is not None and state.mission is not None
        else None
    )
    actions: dict[Action, ActionAvailability] = {}
    start: list[ActionReason] = []
    _start_issues(robot, state, cleaning, conditional, start)
    actions[Action.START] = _result(Action.START, start)

    spot_dock: list[ActionReason] = []
    _spot_dock_issues(state, spot_dock)
    actions[Action.SPOT] = _result(Action.SPOT, spot_dock)

    pause: list[ActionReason] = []
    _cleaning_phase_issues(Action.PAUSE, state, pause)
    actions[Action.PAUSE] = _result(Action.PAUSE, pause)

    resume: list[ActionReason] = []
    _resume_issues(state, resume)
    actions[Action.RESUME] = _result(Action.RESUME, resume)

    stop: list[ActionReason] = []
    _stop_issues(state, stop)
    actions[Action.STOP] = _result(Action.STOP, stop)

    actions[Action.DOCK] = _result(Action.DOCK, spot_dock)

    skip: list[ActionReason] = []
    _capability(skip, robot.capabilities.supports_skip, "skip")
    _cleaning_phase_issues(Action.SKIP, state, skip)
    actions[Action.SKIP] = _result(Action.SKIP, skip)

    actions[Action.FIND] = ActionAvailability(
        Action.FIND, ActionState.AVAILABLE
    )

    mapping: list[ActionReason] = []
    _capability(
        mapping,
        robot.capabilities.supports_persistent_maps,
        "persistent_maps",
    )
    actions[Action.START_MAPPING] = _result(Action.START_MAPPING, mapping)

    invalid_pad = (
        conditional is not None and ReadinessReason.INVALID_PAD in conditional
    )
    for action in _DOCK_ACTIONS:
        actions[action] = _dock_action(
            action, robot, state, settings, invalid_pad=invalid_pad
        )

    actions[Action.SET_CHILD_LOCK] = _child_lock_availability(robot, settings)

    return RobotActions(
        robot_id=robot.robot_id,
        actions=MappingProxyType(actions),
        state=state,
        settings=settings,
        parts=consumables,
    )
