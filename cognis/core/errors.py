"""Core orchestration error types."""

from __future__ import annotations


class ImmutablePrefixUnavailable(RuntimeError):
    """Raised when the immutable prefix cannot be established for a turn."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "unavailable",
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        # Earliest useful retry, when a failed repair started its cooldown.
        self.retry_after_seconds = retry_after_seconds
