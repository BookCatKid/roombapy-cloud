"""Localized Classic help topics for a robot SKU."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .faults import FaultKind, MissionFault
from .readiness import ReadinessReason


@dataclass(frozen=True, slots=True)
class HelpCatalog:
    """Classic help references. Some topics contain a domain without a scheme.

    Unknown topics have no link. Lookups use the downloaded catalog only.
    """

    sku: str
    topics: Mapping[str, str]

    def for_fault(self, fault: MissionFault) -> str | None:
        """Find the help reference for a normalized mission or dock fault."""
        if fault.number is None:
            return None
        match fault.kind:
            case FaultKind.CHARGING:
                return self.topics.get(f"Charging Error {fault.number}")
            case FaultKind.STUCK | FaultKind.DOCK:
                return self.topics.get(f"Error {fault.number}")
            case FaultKind.START_REFUSAL:
                return self._start_refusal(fault.number)
            case FaultKind.MESSAGE:
                return None

    def _start_refusal(self, number: int) -> str | None:
        return self.topics.get(f"Start-Refuse {number}")

    def for_readiness(self, reason: ReadinessReason) -> str | None:
        """Find the start refusal article for a robot readiness reason."""
        return self._start_refusal(reason.value)

    @property
    def pad_installation(self) -> str | None:
        return self.topics.get("installing_pad")

    @property
    def pad_engagement_replacement(self) -> str | None:
        return self.topics.get("replacing_pad_engagement")


def parse_help_catalog(data: Mapping[str, object], *, sku: str) -> HelpCatalog:
    """Classic keeps the first entry for each localized content ID."""
    topics: dict[str, str] = {}
    rows = data.get("otherContent")
    if isinstance(rows, list):
        entries: list[object] = [*rows]
        for entry in entries:
            match entry:
                case {"id": str(key), "content": str(link)}:
                    topics.setdefault(key, link)
                case _:
                    continue
    return HelpCatalog(sku, MappingProxyType(topics))
