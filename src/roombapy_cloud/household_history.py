"""Combined Classic mission history across multiple robots."""

from collections.abc import Iterator
from dataclasses import dataclass, field

from .account import AccountRobot
from .exceptions import RoombaCloudError
from .missions import Mission


@dataclass(frozen=True, slots=True)
class HouseholdMission:
    """One mission report attributed to the exact account robot."""

    robot: AccountRobot = field(repr=False)
    mission: Mission


@dataclass(frozen=True, slots=True)
class HouseholdHistoryFailure:
    """A robot whose history request failed while other robots continued."""

    robot: AccountRobot = field(repr=False)
    error: RoombaCloudError


@dataclass(frozen=True, slots=True)
class HouseholdHistory:
    """Merged robot history ordered by aware report time, newest first.

    Equal report times keep robot request order and each robot's response
    order. Duplicates and separate robots with identical names or mission
    numbers remain distinct. failures is empty for a complete result.
    """

    missions: tuple[HouseholdMission, ...]
    failures: tuple[HouseholdHistoryFailure, ...] = ()

    def __iter__(self) -> Iterator[Mission]:
        """Yield reports for history matching. Use missions for robot details."""
        return (entry.mission for entry in self.missions)

    @property
    def partial(self) -> bool:
        """Whether at least one robot history request failed."""
        return bool(self.failures)
