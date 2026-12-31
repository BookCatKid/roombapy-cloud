"""Classic robot registration and serial history."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NotRequired, TypedDict

from .sku import SkuType, classify_sku


@dataclass(frozen=True, slots=True)
class SerialHistoryEntry:
    serial_number: str = field(repr=False)
    effective_from: datetime


@dataclass(frozen=True, slots=True)
class RobotRegistration:
    """Cloud registration for one account robot, with history in service order."""

    robot_id: str = field(repr=False)
    serial_number: str = field(repr=False)
    sku: str
    first_registered_at: datetime | None
    is_refurbished: bool
    is_raas: bool | None
    is_smartcare: bool | None
    serial_history: tuple[SerialHistoryEntry, ...]

    @property
    def sku_type(self) -> SkuType:
        return classify_sku(self.sku)


class _Serial(TypedDict):
    serial_number: str
    effective_from: int


class RegistrationRecord(TypedDict):
    RobotID: str
    SerialNumber: str
    sku: str
    serial_history: list[_Serial]
    min_utc_reg_date: NotRequired[int | None]
    is_refurbished: NotRequired[bool | None]
    is_raas: NotRequired[bool | None]
    is_smartcare: NotRequired[bool | None]


def parse_robot_registration(
    data: RegistrationRecord, *, robot_id: str
) -> RobotRegistration:
    """Read GetSerialNumberData for the requested robot using Classic flag defaults."""
    if not robot_id or data["RobotID"] != robot_id:
        raise ValueError("Registration does not match the requested robot")
    registered = data.get("min_utc_reg_date")
    raas = data.get("is_raas")
    smartcare = data.get("is_smartcare")
    return RobotRegistration(
        robot_id=robot_id,
        serial_number=data["SerialNumber"],
        sku=data["sku"],
        first_registered_at=(
            datetime.fromtimestamp(registered, UTC)
            if type(registered) is int
            else None
        ),
        is_refurbished=data.get("is_refurbished") is True,
        is_raas=raas if isinstance(raas, bool) else None,
        is_smartcare=smartcare if isinstance(smartcare, bool) else None,
        serial_history=tuple(
            SerialHistoryEntry(
                entry["serial_number"],
                datetime.fromtimestamp(entry["effective_from"], UTC),
            )
            for entry in data["serial_history"]
        ),
    )
