"""What a harness adapter implements, and what the session host gives it."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from cognis.executor.harness.install import HarnessRelease, Installation
from cognis.guardrails_redaction import redact_credential_text, redact_secret_text
from cognis.providers.llm.errors import (
    NATIVE_COMPACTION_FAILED,
    LLMStreamProviderError,
    MidStreamErrorCategory,
    MidStreamErrorPayload,
)
from cognis.providers.llm.harness_contracts import (
    HarnessConfig,
    HarnessCredential,
    HarnessErrorCode,
    HarnessEvent,
    HarnessMessage,
)


class HarnessProviderError(LLMStreamProviderError):
    """The exchange failed after a provider request may have been sent."""

    def __init__(
        self,
        message: str,
        *,
        category: MidStreamErrorCategory = MidStreamErrorCategory.OTHER,
        retry_after_seconds: float | None = None,
        native_compaction_failed: bool = False,
    ) -> None:
        payload: MidStreamErrorPayload = {
            "category": category.value,
            "code": HarnessErrorCode.PROVIDER.value,
            "message": message[:500],
            "retry_after_seconds": retry_after_seconds,
        }
        if native_compaction_failed:
            # The harness already tried to make the conversation fit; asking it again
            # costs the same rejected requests.
            payload["details"] = {NATIVE_COMPACTION_FAILED: True}
        super().__init__(message[:500], payload=payload)


def without_credentials(text: str, credential: HarnessCredential) -> str:
    """Make text of a vendor fit for users: it can quote the request that failed.

    Call it before the text is shortened, which could leave a part of the credential.
    """

    known = redact_secret_text(text, [credential.api_key])
    # Far more than is shown, and little enough for patterns that read text repeatedly.
    return redact_credential_text(known[:4_000])


@dataclass(frozen=True, slots=True)
class SessionSpec:
    """Everything a session needs to start. ``directory`` is private to the session."""

    installation: Installation
    directory: Path
    config: HarnessConfig
    credential: HarnessCredential
    # JSON Lines of an existing session, by subpath; empty for a new session.
    transcript: dict[str | None, Path] = field(default_factory=dict)
    native_session_id: str | None = None
    # Continue ``transcript`` under a new native session and report it completely.
    fork: bool = False
    # Tells the host that the process ended by itself.
    on_exit: Callable[[], None] = lambda: None


@dataclass(frozen=True, slots=True)
class Turn:
    """The input of one exchange."""

    delta: list[HarnessMessage]
    anchor: str | None = None
    compact: bool = False
    after_compaction: list[HarnessMessage] = field(default_factory=list)

    def compaction_anchor(self) -> str:
        """Return the anchor of a compaction of this turn.

        The anchor marks what the harness has seen. A compaction that also took the
        delta has seen more than the old anchor, and its summary absorbed tool results
        whose calls are gone: a new anchor, which Cognis messages do not carry, makes the
        next exchange start the session again from the compacted Cognis history instead
        of sending the delta twice.
        """

        if self.anchor is not None and not self.delta:
            return self.anchor
        return f"compaction-{uuid.uuid4().hex}"


@dataclass(frozen=True, slots=True)
class Outcome:
    """A finished model response."""

    response_id: str
    finish_reason: str
    usage: dict[str, Any]
    transcript_complete: bool
    open_tool_calls: list[str] = field(default_factory=list)


class ExchangeSink(Protocol):
    """Receives the answer while it streams."""

    def text(self, value: str) -> None:
        """Report answer text."""

    def reasoning(self, value: str) -> None:
        """Report readable thinking."""

    def tool_call(
        self, index: int, *, call_id: str | None = None, name: str | None = None, arguments: str
    ) -> None:
        """Report the start of a tool call, or the next piece of its JSON arguments."""

    def event(self, event: HarnessEvent) -> None:
        """Report a harness event. Transcript entries must come in native order."""

    def request_sent(self) -> None:
        """Mark that the provider was called."""

    def observe(self, native_event: dict[str, Any]) -> None:
        """Offer a native provider event to usage accounting."""


class HarnessSession(Protocol):
    """One harness process and its transcript."""

    native_session_id: str

    @property
    def alive(self) -> bool:
        """Whether the next exchange can go to this process."""

    def accepts(self, turn: Turn) -> bool:
        """Whether the live process can take ``turn`` without reopening."""

    async def exchange(self, turn: Turn, sink: ExchangeSink) -> Outcome:
        """Deliver ``turn`` and stream one answer, or compact.

        The first call starts the process. Returns only after every transcript entry up
        to the answer went to ``sink``. Any exception makes the session unusable.
        """

    async def close(self) -> None:
        """End the process at once, also in the middle of an exchange."""


class HarnessAdapter(Protocol):
    """Creates sessions of one harness."""

    release: HarnessRelease
    usage_profile: Literal["openai", "anthropic"]

    def open(self, spec: SessionSpec) -> HarnessSession:
        """Create a session; its process starts with the first exchange."""
