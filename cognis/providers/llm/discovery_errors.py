"""Errors of live model discovery."""

from __future__ import annotations

from typing import Any


class LiveModelListUnavailable(RuntimeError):
    """The provider's live model list could not be fetched.

    ``fallback`` is the bundled list the provider would most likely offer. People
    may pick from it, but it is no evidence of what the provider offers now, so
    model discovery records the run as failed and never retires models by it.
    """

    def __init__(self, provider_id: str, fallback: list[dict[str, Any]]) -> None:
        super().__init__(f"Live model list of {provider_id} is unavailable")
        self.fallback = fallback
