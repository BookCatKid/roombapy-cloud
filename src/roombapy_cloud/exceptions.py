"""Expected failures when talking to Classic services."""

from typing import Protocol


class RoombaCloudError(Exception):
    """Base class for cloud client failures."""


class RoombaCloudConnectionError(RoombaCloudError, ConnectionError):
    """A connection could not be opened or was lost."""


class RoombaCloudAuthError(RoombaCloudConnectionError):
    """The account could not be authenticated."""

    def __init__(
        self, message: str, *, status_code: int | None = None
    ) -> None:
        self.status_code: int | None = status_code
        if status_code is not None:
            message = f"{message} (HTTP {status_code})"
        super().__init__(message)


class RoombaCloudServiceError(RoombaCloudError):
    """A service rejected a request or returned an unusable response."""


class CloudResponseError(RoombaCloudServiceError):
    """An HTTP failure without private URLs or response bodies."""

    def __init__(self, status_code: int, *, reason: str | None = None) -> None:
        self.status_code: int = status_code
        self.reason: str | None = reason
        message = f"Classic service returned HTTP {status_code}"
        super().__init__(f"{message} ({reason})" if reason else message)

    def is_generic(self, status_code: int) -> bool:
        """Whether the status is the only known reason for this failure."""
        return self.status_code == status_code and self.reason is None


class AmbiguousCandidate(Protocol):
    """A named Classic object that can match a target selector."""

    @property
    def name(self) -> str | None: ...


class AmbiguousTargetError(ValueError):
    """Multiple Classic objects match one exact name."""

    kind: str
    candidates: tuple[AmbiguousCandidate, ...]

    def __init__(
        self,
        kind: str,
        candidates: tuple[AmbiguousCandidate, ...],
    ) -> None:
        self.kind = kind
        self.candidates = candidates
        super().__init__(
            f"Ambiguous {kind} name; choose an explicit target or narrower scope"
        )
