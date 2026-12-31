"""Identity shared by mission history and timeline reports."""

from typing import Protocol


class MissionReference(Protocol):
    """A mission number is only unique within a robot's history."""

    @property
    def robot_id(self) -> str | None: ...

    @property
    def number(self) -> int: ...
