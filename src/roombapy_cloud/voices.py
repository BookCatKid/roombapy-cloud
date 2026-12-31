"""Robot language selections and installed voice packs."""

from dataclasses import dataclass, field
from typing import TypedDict


class _Pack(TypedDict):
    langs: list[str]


class _Packs(TypedDict, total=False):
    sLang: str
    dLangs: _Pack
    uLangs: _Pack


class VoiceFields(TypedDict, total=False):
    language: int
    langs: list[dict[str, int]]
    langs2: _Packs


class _Selection(TypedDict):
    sLang: str


class VoiceChange(TypedDict, total=False):
    language: int
    langs2: _Selection


@dataclass(frozen=True, slots=True)
class RobotVoice:
    """Spoken locale and optional voice variant, such as en-US and 2."""

    locale: str
    variant: str | None = None
    _language_id: int | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_wire(
        cls, key: str, language_id: int | None = None
    ) -> "RobotVoice":
        locale, separator, variant = key.partition("_")
        if not locale or (separator and not variant):
            raise ValueError("Invalid robot voice name")
        return cls(locale, variant or None, language_id)

    def selection_payload(self) -> VoiceChange:
        if self._language_id is not None:
            return {"language": self._language_id}
        key = self.locale
        if self.variant is not None:
            key += "_" + self.variant
        return {"langs2": {"sLang": key}}


def read_voices(
    reported: VoiceFields,
) -> tuple[RobotVoice | None, tuple[RobotVoice, ...] | None]:
    """Resolve legacy IDs using this robot's table, preserving pack variants."""
    if "langs2" in reported:
        packs = reported["langs2"]
        current = (
            RobotVoice.from_wire(packs["sLang"]) if "sLang" in packs else None
        )
        if "dLangs" not in packs:
            return current, None
        options: list[RobotVoice] = []
        installed = [packs["dLangs"]]
        if "uLangs" in packs:
            installed.append(packs["uLangs"])
        for pack in installed:
            names = pack["langs"]
            for name in names:
                voice = RobotVoice.from_wire(name)
                if voice not in options:
                    options.append(voice)
        return current, tuple(options)

    selected = reported.get("language")
    if "language" in reported and type(selected) is not int:
        raise TypeError("Expected a numeric language selection")
    if "langs" not in reported:
        return None, None
    by_id: dict[int, RobotVoice] = {}
    for entry in reported["langs"]:
        for name, identifier in entry.items():
            if type(identifier) is not int:
                raise TypeError("Expected a numeric language identifier")
            voice = RobotVoice.from_wire(name, identifier)
            if identifier in by_id and by_id[identifier] != voice:
                raise ValueError("Ambiguous robot language identifier")
            by_id[identifier] = voice
    return (
        by_id.get(selected) if selected is not None else None,
        tuple(by_id.values()),
    )
