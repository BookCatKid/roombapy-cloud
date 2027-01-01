"""Classic account device enumeration."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import NotRequired, TypedDict

from .exceptions import AmbiguousTargetError
from .lights import ChargingLightPattern
from .modes import OperatingMode, read_operating_mode
from .preferences import CleaningPasses
from .profiles import ProductProfile, SuctionLevel, product_profile_for_sku
from .sku import SkuType, classify_sku, is_japan_sku

_TEAM_MODELS = frozenset(
    {
        SkuType.EL_PASO,
        SkuType.LAREDO,
        SkuType.LEWIS,
        SkuType.SAN_MARINO,
        SkuType.SOHO,
        SkuType.DAREDEVIL,
        SkuType.EVA,
        SkuType.SAPPHIRE,
        SkuType.STINGRAY,
        SkuType.RUBY,
        SkuType.CONGO_VACUUM,
        SkuType.CONGO_COMBO,
    }
)


class ScheduleType(IntEnum):
    ONCE_DAILY = 0
    MULTIPLE = 1
    MULTIPLE_V2 = 2
    MULTIPLE_V3 = 3

    @property
    def interval_minutes(self) -> int:
        """Minute step offered by the Classic schedule editor."""
        return 15 if self is ScheduleType.ONCE_DAILY else 1


@dataclass(frozen=True, slots=True)
class RobotCapabilities:
    """App feature checks. Missing evidence for a feature is unknown.

    aws_compatible_firmware is the Classic SKU and version check. An explicit
    MQTT protocol can enable AWS independently of the firmware version.
    Guided mapping identifies models with an app setup flow. Use
    supports_persistent_maps to check the robot's reported map format.
    supports_dirt_count_without_map is Classic's mapless history check.
    Mission.dirt_events retains the actual reading when reported.
    """

    supports_named_shadows: bool
    schedule_type: ScheduleType | int | None
    supports_static_maps: bool | None
    supports_static_umf_maps: bool | None
    supports_persistent_maps: bool | None
    supports_dock_communication: bool | None
    supports_teaming: bool | None
    supports_clean_zones: bool | None = None
    supports_room_ordering: bool | None = None
    supports_keep_out_zones: bool | None = None
    supports_no_mop_zones: bool | None = None
    supports_5ghz_provisioning: bool | None = None
    supports_language_selection: bool | None = None
    supports_single_language_ota: bool | None = None
    supports_multi_language_ota: bool | None = None
    supports_remote_and_local_ota: bool | None = None
    supports_remote_local_and_meta_ota: bool | None = None
    supports_area_tags: bool | None = None
    supports_continuous_learning: bool | None = None
    limited_to_one_map: bool | None = None
    supports_dock_end_now: bool | None = None
    supports_skip: bool | None = None
    supports_mid_mission_editing: bool | None = None
    supports_pad_washing: bool | None = None
    supports_zone_based_pad_washing: bool | None = None
    supports_dirty_pad_pause: bool | None = None
    supports_pad_drying: bool | None = None
    aws_compatible_firmware: bool | None = None
    supports_two_pass: bool | None = None
    supports_automatic_passes: bool | None = None
    supports_carpet_boost: bool | None = None
    supports_bin_pause: bool | None = None
    supports_start_mission_with_bin_full: bool | None = None
    supports_edge_cleaning: bool | None = None
    supports_mission_passes: bool | None = None
    supports_mission_vacuum_power: bool | None = None
    supports_obstacle_avoidance: bool | None = None
    supports_careful_drive: bool | None = None
    supports_mission_careful_drive: bool | None = None
    supports_mission_mode_selection: bool | None = None
    supports_mop_only: bool | None = None
    supports_mission_pad_wetness: bool | None = None
    supports_mission_scrub: bool | None = None
    supports_schedule_preferences: bool | None = None
    supports_very_low_power_mode: bool | None = None
    supports_suction_level: bool | None = None
    supports_pad_plate_wetness: bool | None = None
    supports_wifi_device_localization: bool | None = None
    supports_ble_device_localization: bool | None = None
    supports_tile_scan: bool | None = None
    supports_guided_mapping: bool | None = None
    supports_wifi_heat_maps: bool | None = None
    supports_lapis_bin: bool | None = None
    lapis_bin_enabled: bool | None = None
    supports_navigation_strategy: bool | None = None
    supports_pass_overlap: bool | None = None
    supports_mission_timeline: bool | None = None
    supports_dirt_count_without_map: bool | None = None
    supports_smart_clean: bool | None = None
    operating_modes: OperatingMode | None = None

    @property
    def supports_multiple_schedules(self) -> bool | None:
        """True for multi-entry schedules, False for one start per day."""
        if not isinstance(self.schedule_type, ScheduleType):
            return None
        return self.schedule_type is not ScheduleType.ONCE_DAILY

    @property
    def supports_map_upload(self) -> bool | None:
        """Whether this robot supports static or persistent cloud maps."""
        formats = (
            self.supports_static_maps,
            self.supports_static_umf_maps,
            self.supports_persistent_maps,
        )
        if any(formats):
            return True
        return None if None in formats else False


class RobotOwnership(StrEnum):
    """Classic service ownership, independent of shared access."""

    UNKNOWN = "unknown"
    UNOWNED = "unowned"
    CURRENT_USER = "current_user"
    OTHER_USER = "other_user"

    @classmethod
    def from_report(cls, value: str) -> "RobotOwnership":
        match value:
            case "UNOWNED":
                return cls.UNOWNED
            case "OWNED_BY_CALLER":
                return cls.CURRENT_USER
            case "OWNED_BY_OTHER_USER":
                return cls.OTHER_USER
            case _:
                return cls.UNKNOWN


@dataclass(frozen=True, slots=True)
class AccountRobot:
    """A Classic sync candidate. Ownership is None until explicitly checked."""

    robot_id: str
    name: str | None
    sku: str
    sku_type: SkuType
    software_version: str | None
    deployment_id: str | None
    capabilities: RobotCapabilities
    local_password: str = field(repr=False)
    user_cert: bool = False
    ownership: RobotOwnership | None = field(default=None, compare=False)

    @property
    def product_profile(self) -> ProductProfile | None:
        return product_profile_for_sku(self.sku)

    @property
    def charging_light_options(
        self,
    ) -> tuple[ChargingLightPattern, ...] | None:
        """Return ring choices in app order, or None for an unrecognized profile."""
        profile = self.product_profile
        return None if profile is None else profile.charging_light_patterns

    @property
    def suction_level_options(self) -> tuple[SuctionLevel, ...] | None:
        """Return supported levels, an empty tuple if unavailable, or None if unknown."""
        profile = self.product_profile
        supported = self.capabilities.supports_suction_level
        if supported is False or (
            profile is not None and not profile.suction_levels
        ):
            return ()
        if profile is None or supported is None:
            return None
        return profile.suction_levels

    @property
    def cleaning_pass_options(self) -> tuple[CleaningPasses, ...] | None:
        """Confirmed persistent pass settings, or None if unknown."""
        double = self.capabilities.supports_two_pass
        auto = self.capabilities.supports_automatic_passes
        if not double and not auto:
            return None if double is None or auto is None else ()
        choices = [CleaningPasses.SINGLE]
        if double:
            choices.append(CleaningPasses.DOUBLE)
        if auto:
            choices.append(CleaningPasses.AUTO)
        return tuple(choices)

    @property
    def mission_pass_options(self) -> tuple[CleaningPasses, ...] | None:
        """Pass choices for one run. Automatic passes are persistent only."""
        supported = self.capabilities.supports_mission_passes
        if supported is None:
            return None
        return (
            (CleaningPasses.SINGLE, CleaningPasses.DOUBLE) if supported else ()
        )

    @property
    def cleaning_mode_options(self) -> tuple[OperatingMode, ...] | None:
        """Selectable modes for one run. An empty tuple means no selection."""
        supported = self.capabilities.supports_mission_mode_selection
        if supported is None:
            return None
        if not supported:
            return ()
        vacuum = OperatingMode.VACUUMING
        mop = OperatingMode.MOPPING
        choices = (vacuum, vacuum | mop)
        return (
            (*choices, mop) if self.capabilities.supports_mop_only else choices
        )

    def can_lead_team(self, other: "AccountRobot") -> bool | None:
        """Check this robot as the vacuum and the other robot as the mop."""
        if self.robot_id == other.robot_id:
            return False
        if (
            self.sku_type not in _TEAM_MODELS
            or other.sku_type not in _TEAM_MODELS
            or not self.supports_vacuuming
            or not other.supports_mopping
        ):
            return False
        support = (
            self.capabilities.supports_teaming,
            other.capabilities.supports_teaming,
        )
        if False in support:
            return False
        return None if None in support else True

    def can_team_with(self, other: "AccountRobot") -> bool | None:
        """Check either role. None means device support is unconfirmed."""
        forward = self.can_lead_team(other)
        return other.can_lead_team(self) if forward is False else forward

    @property
    def supports_vacuuming(self) -> bool:
        """Whether Classic identifies this SKU as vacuum-capable."""
        return self.sku_type in {
            SkuType.EL_PASO,
            SkuType.LAREDO,
            SkuType.MARCONI,
            SkuType.HERTZ,
            SkuType.NINGBO,
            SkuType.AERO,
            SkuType.LEWIS,
            SkuType.SOHO,
            SkuType.ATLANTIS,
            SkuType.DAREDEVIL,
            SkuType.ELEKTRA,
            SkuType.SAPPHIRE,
            SkuType.EVA,
            SkuType.STINGRAY,
            SkuType.RUBY,
            SkuType.CONGO_VACUUM,
            SkuType.CONGO_COMBO,
        }

    @property
    def supports_mopping(self) -> bool:
        """Whether Classic identifies this SKU as mop-capable."""
        return self.sku_type in {
            SkuType.ALTADENA,
            SkuType.SAN_MARINO,
            SkuType.ATLANTIS,
            SkuType.STINGRAY,
            SkuType.CONGO_COMBO,
        }

    @property
    def supports_mowing(self) -> bool:
        """Whether Classic identifies this SKU as a mower."""
        return self.sku_type is SkuType.WICHITA

    @property
    def supports_dock_evacuation_history(self) -> bool:
        """Whether the Classic app offers history for this SKU, independent of dock presence."""
        return self.sku_type in {
            SkuType.LEWIS,
            SkuType.SOHO,
            SkuType.DAREDEVIL,
            SkuType.SAPPHIRE,
            SkuType.EVA,
            SkuType.STINGRAY,
            SkuType.RUBY,
        }


def resolve_robot(robots: Iterable[AccountRobot], name: str) -> AccountRobot:
    """Return the robot with this exact name, or fail on a duplicate.

    Classic does not require unique robot names. Every matching robot is
    exposed through AmbiguousTargetError.candidates in account order.
    """
    matches = tuple(robot for robot in robots if name and robot.name == name)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError("No robot matches the requested name")
    raise AmbiguousTargetError("robot", matches)


_RadioFields = TypedDict("_RadioFields", {"5ghz": int}, total=False)


class CapabilityFields(_RadioFields, total=False):
    lang: int
    langOta: int
    ota: int
    ns: int
    tLine: int
    sched: int
    maps: int
    pmaps: int
    wDevLoc: int
    bleDevLoc: int
    tileScan: int
    team: int
    addOnHw: int
    dockComm: int
    dPause: int
    edge: int
    eco: int
    multiPass: int
    carpetBoost: int
    suctionLvl: int
    ppWetLvl: int
    odoa: int
    gentle: int
    oMode: int | None
    scrub: int
    mc: int
    pw: int
    pd: int
    binFullDetect: int


def _firmware_release(version: str | None) -> tuple[int, int, int] | None:
    if not version:
        return None
    # Classic reads the first +version+ component, excluding the +we+ build marker.
    wrapped = re.search(r"\+(?!we)([^+]*)\+", version, re.IGNORECASE)
    release = wrapped[1] if wrapped else version
    match = re.fullmatch(
        r"[vV]?([0-9]+)(?:\.([0-9]+)(?:\.([0-9]+))?)?(?:[-+].*)?", release
    )
    if not match:
        return None
    major, minor, build = map(int, match.groups("0"))
    if (major, minor, build) == (0, 0, 0):
        return None
    return major, minor, build


def _teaming(
    sku: str | None, at_least_v2: bool | None, flag: int | None
) -> bool | None:
    if sku is None:
        return None
    model = sku.upper()
    if model.startswith("I1"):
        return False
    if flag == 1 or model.startswith(("A", "P")):
        return True
    if model.startswith("R9"):
        return at_least_v2
    return None if flag is None else False


def _level_support(value: int | None) -> bool | None:
    if value is None:
        return None
    return None if value == -1 else value > 0


class DigitalCapabilityFields(TypedDict, total=False):
    appVer: int
    smartClean: int


def read_capabilities(
    cap: CapabilityFields | None,
    digital: DigitalCapabilityFields | None,
    sku: str | None,
    version: str | None,
    *,
    category: SkuType | None,
    sold_as_sku: str | None = None,
) -> RobotCapabilities:
    missing_record = cap is None
    schedule: ScheduleType | int | None = None
    if cap is not None:
        for key, code in cap.items():
            if (
                key in CapabilityFields.__optional_keys__
                and code is not None
                and type(code) is not int
            ):
                label = "teaming" if key == "team" else key
                raise TypeError(f"Expected an integer {label} capability")
        value = cap.get("sched", 0)
        if type(value) is not int:
            raise TypeError("Expected an integer schedule capability")
        if value == -1:
            value = 0
        schedule = ScheduleType(value) if value in ScheduleType else value
    else:
        cap = {}
    smart_clean = digital.get("smartClean") if digital is not None else None
    if smart_clean is not None and type(smart_clean) is not int:
        raise TypeError("Expected an integer Smart Clean capability")
    timeline = cap.get("tLine")
    maps = cap.get("maps")
    profile = cap.get("pmaps")
    wifi = cap.get("wDevLoc")
    ble = cap.get("bleDevLoc")
    tile_scan = cap.get("tileScan")
    persistent = None if maps is None else maps == 3

    def localization(code: int | None, required: int) -> bool | None:
        if persistent is not True:
            return persistent
        return None if code is None else code == required

    def map_feature(profiles: tuple[int, ...]) -> bool | None:
        # Android uses membership in a separate set for each map capability.
        if persistent is not True:
            return persistent
        if profile is None:
            return None
        return profile in profiles

    release = _firmware_release(version)
    at_least_v2 = None if release is None else release >= (2, 0, 0)
    aws_compatible = None
    if category is not None:
        aws_compatible = False if category is SkuType.ALTADENA else at_least_v2

    guided_mapping = wifi_heat_maps = None
    if category not in (None, SkuType.UNKNOWN):
        guided_mapping = category in (
            SkuType.LEWIS,
            SkuType.SAN_MARINO,
            SkuType.SOHO,
            SkuType.DAREDEVIL,
            SkuType.SAPPHIRE,
            SkuType.STINGRAY,
            SkuType.RUBY,
        )
        wifi_heat_maps = category in (SkuType.EL_PASO, SkuType.LAREDO) and (
            None if release is None else release >= (2, 4, 4)
        )

    series_900 = bool(sku and sku.upper().startswith("R9"))
    low_power = None
    if sku:
        if is_japan_sku(sku):
            low_power = False
        elif series_900:
            low_power = True
        elif "eco" in cap:
            low_power = cap["eco"] > 0

    passes = cap.get("multiPass")
    two_pass = None if passes in (None, -1) else passes in (1, 2)
    if two_pass is None and series_900:
        two_pass = True
    mission_passes = two_pass
    if missing_record:
        automatic = None if release is None else release >= (1, 5, 2)
    else:
        automatic = None if passes in (None, -1) else passes in (2, 3)
    edge = cap.get("edge")
    edge_cleaning = None if edge is None else edge > 0
    if series_900:
        edge_cleaning = True
    bin_pause = (
        None
        if category is None
        else category in (SkuType.EL_PASO, SkuType.LAREDO, SkuType.SOHO)
    )
    boost = cap.get("carpetBoost")
    carpet_boost = None if boost is None else boost > 0
    if category in (SkuType.EL_PASO, SkuType.LAREDO):
        carpet_boost = category is SkuType.EL_PASO
    avoidance = cap.get("odoa")
    gentle = cap.get("gentle")
    # CleaningPreferencesMaps exposes different options for each SKU family.
    advanced = map_feature((9, 10, 11, 12))
    if category in (
        SkuType.SOHO,
        SkuType.SAPPHIRE,
        SkuType.RUBY,
        SkuType.STINGRAY,
    ):
        power = advanced and carpet_boost
        careful = advanced and (None if gentle is None else gentle > 0)
    else:
        power = advanced if category is SkuType.EL_PASO else False
        careful = False
        if category not in (SkuType.EL_PASO, SkuType.LEWIS, SkuType.DAREDEVIL):
            mission_passes = False
    raw_modes = cap.get("oMode")
    modes = None if raw_modes == -1 else read_operating_mode(raw_modes)
    scrub = cap.get("scrub")
    combo = category is SkuType.STINGRAY and advanced
    mop_only = combo and (
        None if modes is None else OperatingMode.MOP_ONLY in modes
    )
    vacuum_mop = OperatingMode.VACUUMING | OperatingMode.MOPPING
    select_mode = combo and (
        None if modes is None else vacuum_mop in modes or mop_only
    )
    pad_wetness = advanced if category is SkuType.SAN_MARINO else select_mode
    scrubbing = select_mode and (None if scrub is None else scrub > 0)
    schedule_preferences = None
    if isinstance(schedule, ScheduleType) and category not in (
        None,
        SkuType.UNKNOWN,
    ):
        schedule_preferences = (
            schedule is not ScheduleType.ONCE_DAILY
            and category not in (SkuType.SAN_MARINO, SkuType.WICHITA)
        )
    if category in (None, SkuType.UNKNOWN):
        mission_passes = power = careful = None
        select_mode = mop_only = pad_wetness = scrubbing = None
    hardware = cap.get("addOnHw")
    lapis_supported = lapis_enabled = None
    if hardware is not None and hardware >= 0:
        lapis_supported = bool(hardware & 1)
        lapis_enabled = bool(hardware & 2)
    dock = cap.get("dockComm")
    end_now = cap.get("dPause")
    mid_mission = cap.get("mc")
    wash = cap.get("pw")
    dry = cap.get("pd")
    bin_full_detect = cap.get("binFullDetect")
    product = classify_sku(sold_as_sku) if sold_as_sku else category
    five_ghz = cap.get("5ghz")
    language = cap.get("lang")
    language_ota = cap.get("langOta")
    ota = cap.get("ota")
    return RobotCapabilities(
        supports_5ghz_provisioning=None if five_ghz is None else five_ghz == 1,
        supports_language_selection=None
        if language is None
        else language in (1, 2),
        supports_single_language_ota=None
        if language_ota is None
        else language_ota == 2,
        supports_multi_language_ota=series_900
        or (None if language_ota is None else language_ota == 1),
        supports_remote_and_local_ota=series_900
        or (None if ota is None else ota == 1),
        supports_remote_local_and_meta_ota=None if ota is None else ota == 2,
        supports_named_shadows=cap.get("ns") == 1,
        supports_smart_clean=None
        if smart_clean in (None, -1)
        else smart_clean == 1,
        supports_mission_timeline=None if timeline is None else timeline > 1,
        supports_dirt_count_without_map=(
            None
            if product in (None, SkuType.UNKNOWN)
            else product not in (SkuType.WICHITA, SkuType.ATLANTIS)
        ),
        schedule_type=schedule,
        supports_static_maps=None if maps is None else maps in (1, 2),
        supports_static_umf_maps=None if maps is None else maps in (2, 4),
        supports_persistent_maps=persistent,
        supports_guided_mapping=guided_mapping,
        supports_navigation_strategy=(
            None
            if category in (None, SkuType.UNKNOWN)
            else category is SkuType.ATLANTIS
        ),
        supports_pass_overlap=(
            None
            if category in (None, SkuType.UNKNOWN)
            else category is SkuType.SAN_MARINO
        ),
        supports_wifi_heat_maps=wifi_heat_maps,
        supports_lapis_bin=lapis_supported,
        lapis_bin_enabled=lapis_enabled,
        supports_wifi_device_localization=localization(wifi, 2),
        supports_ble_device_localization=localization(ble, 1),
        supports_tile_scan=None if tile_scan is None else tile_scan == 1,
        supports_clean_zones=map_feature((3, 4, 5, 7, 8, 9, 10, 11, 12)),
        supports_room_ordering=map_feature((3, 4, 5, 6, 7, 8, 9, 10, 11, 12)),
        supports_keep_out_zones=map_feature(
            (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12)
        ),
        supports_no_mop_zones=map_feature((8, 9, 11)),
        supports_area_tags=map_feature((7, 8, 9, 10, 11, 12)),
        supports_continuous_learning=map_feature((4, 5, 7, 8, 9, 10, 11, 12)),
        limited_to_one_map=map_feature((6,)),
        supports_dock_end_now=None if end_now is None else end_now == 1,
        supports_skip=None if mid_mission is None else mid_mission in (2, 3),
        supports_mid_mission_editing=None
        if mid_mission is None
        else mid_mission == 3,
        supports_pad_washing=None if wash is None else wash > 0,
        supports_zone_based_pad_washing=None if wash is None else wash > 1,
        supports_dirty_pad_pause=None if wash is None else wash == 1,
        supports_pad_drying=None if dry is None else dry == 1,
        supports_dock_communication=None if dock is None else dock > 0,
        supports_teaming=_teaming(sku, at_least_v2, cap.get("team")),
        aws_compatible_firmware=aws_compatible,
        supports_two_pass=two_pass,
        supports_automatic_passes=automatic,
        supports_carpet_boost=carpet_boost,
        supports_suction_level=_level_support(cap.get("suctionLvl")),
        supports_pad_plate_wetness=_level_support(cap.get("ppWetLvl")),
        supports_bin_pause=bin_pause,
        supports_start_mission_with_bin_full=None
        if bin_full_detect is None
        else bin_full_detect == 2,
        supports_edge_cleaning=edge_cleaning,
        supports_mission_passes=mission_passes,
        supports_mission_vacuum_power=power,
        supports_obstacle_avoidance=None
        if avoidance is None
        else avoidance > 0,
        supports_careful_drive=None if gentle is None else gentle == 1,
        supports_mission_careful_drive=careful,
        supports_mission_mode_selection=select_mode,
        supports_mop_only=mop_only,
        supports_mission_pad_wetness=pad_wetness,
        supports_mission_scrub=scrubbing,
        supports_schedule_preferences=schedule_preferences,
        supports_very_low_power_mode=low_power,
        operating_modes=modes,
    )


class _Robot(TypedDict, total=False):
    sku: str
    name: str
    softwareVer: str | None
    svcDeplId: str
    password: str
    cap: CapabilityFields | None
    digiCap: DigitalCapabilityFields | None
    user_cert: bool


class LoginPayload(TypedDict):
    robots: dict[str, _Robot]
    app_cert: NotRequired[str | None]


class RobotOmission(StrEnum):
    """Reason an account entry was excluded from Classic synchronization."""

    OTHER_APP = "other_app"
    MISSING_SKU = "missing_sku"
    UNKNOWN_SKU = "unknown_sku"
    MISSING_DEVICE_CREDENTIAL = "missing_device_credential"


@dataclass(frozen=True, slots=True)
class LiveRouteIssue:
    """A missing discovery field that prevents a live connection."""

    robot: AccountRobot
    reason: str


@dataclass(frozen=True, slots=True)
class AccountInventory:
    """Classic candidates and anonymous omissions in account order.

    registered_elsewhere is None until ownership is requested. It includes
    only confirmed registrations to another account.
    Unrouted robots lack a gateway and may still have live access.
    live_route_issues identifies incomplete MQTT endpoints independently of login.
    without_live_authorization lists robots without a current device token
    at the time of the inventory read. It does not indicate hardware support.
    """

    robots: tuple[AccountRobot, ...]
    omissions: tuple[RobotOmission, ...]
    unrouted: tuple[AccountRobot, ...] = ()
    without_live_authorization: tuple[AccountRobot, ...] = ()
    registered_elsewhere: tuple[AccountRobot, ...] | None = None
    live_route_issues: tuple[LiveRouteIssue, ...] = ()

    @property
    def empty(self) -> bool:
        """Whether the successful account response contained no entries."""
        return not self.robots and not self.omissions

    def includes(self, robot: AccountRobot) -> bool:
        """Check whether this device still belongs to the same deployment."""
        return self.current_robot(robot) is not None

    def current_robot(self, robot: AccountRobot) -> AccountRobot | None:
        """Return this inventory's record for the same robot and deployment."""
        for candidate in self.robots:
            if (
                candidate.robot_id == robot.robot_id
                and candidate.deployment_id == robot.deployment_id
            ):
                return candidate
        return None


def read_inventory(response: LoginPayload) -> AccountInventory:
    """Read Classic robots and apply sync eligibility."""
    records = response["robots"]
    omissions: list[RobotOmission] = []
    robots: list[AccountRobot] = []
    for robot_id, row in sorted(records.items()):
        digital = row.get("digiCap")
        if digital is not None and digital.get("appVer") not in (None, -1, 0):
            omissions.append(RobotOmission.OTHER_APP)
            continue
        sku = row.get("sku")
        if not sku:
            omissions.append(RobotOmission.MISSING_SKU)
            continue
        local_password = row.get("password")
        if not local_password:
            omissions.append(RobotOmission.MISSING_DEVICE_CREDENTIAL)
            continue
        category = classify_sku(sku)
        if category is SkuType.UNKNOWN:
            omissions.append(RobotOmission.UNKNOWN_SKU)
            continue
        version = row.get("softwareVer")
        robots.append(
            AccountRobot(
                robot_id=robot_id,
                name=row.get("name"),
                sku=sku,
                sku_type=category,
                software_version=version,
                deployment_id=row.get("svcDeplId"),
                capabilities=read_capabilities(
                    row.get("cap"), digital, sku, version, category=category
                ),
                local_password=local_password,
                user_cert=row.get("user_cert") is True,
            )
        )
    return AccountInventory(tuple(robots), tuple(omissions))
