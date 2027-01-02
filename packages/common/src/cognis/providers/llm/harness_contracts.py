"""Wire contract between the controller and an executor that hosts harness sessions.

A harness (Claude Code, Codex) keeps the model conversation of one Cognis session
in a live process on an executor. One exchange is one model response: the
controller sends what happened since the harness's last answer, and the executor
streams the answer back. Tool calls of that answer stay open inside the harness
until the next exchange delivers their results. See ``docs/specs/17-harness-providers.md``.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

# Negotiated at ``executor.ready``. An executor without it never gets a harness call.
HARNESS_PROTOCOL = "harness-v1"

# ``backend`` of the existing ``llm.complete`` RPC, and the request key that carries
# :class:`HarnessExchangeRequest`.
HARNESS_BACKEND = "harness"
HARNESS_REQUEST_KEY = "harness"

# Key of a streamed chunk that carries one :data:`HarnessEvent`, and of the terminal
# ``backend_metadata`` entry that carries :class:`HarnessExchangeResult`.
HARNESS_EVENT_KEY = "harness_event"
HARNESS_RESULT_KEY = "harness"
# Entry of the ``llm.cancel`` reply: every :class:`HarnessUsageEvent` of that exchange.
HARNESS_USAGE_KEY = "harness_usage"

# RPCs beside ``llm.complete`` and ``llm.cancel``.
HARNESS_PREPARE_METHOD = "harness.prepare"
HARNESS_TRANSCRIPT_PART_METHOD = "harness.transcript_part"
HARNESS_CLOSE_METHOD = "harness.close"

# Raw transcript bytes in one part, well below the WebSocket message limit.
HARNESS_TRANSCRIPT_PART_BYTES = 4 * 1024 * 1024

# Executor config key of :class:`HarnessRuntimeConfig`, and the key under which
# ``executor.ready``, heartbeats and the runtime metadata report one
# :class:`HarnessRuntimeStatus` per :class:`HarnessKind`.
HARNESS_RUNTIME_CONFIG_KEY = "harness_runtime"
HARNESS_RUNTIMES_KEY = "harness_runtimes"


class HarnessKind(StrEnum):
    """Supported harnesses; the value is also the provider preset."""

    CLAUDE_CODE = "claude_code"
    CODEX = "codex_cli"


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HarnessTool(_Contract):
    """One tool as the harness offers it to the model (dialect names)."""

    name: str
    description: str = ""
    input_schema: dict[str, Any]
    read_only: bool = False


class HarnessTextBlock(_Contract):
    type: Literal["text"] = "text"
    text: str


class HarnessImageBlock(_Contract):
    type: Literal["image"] = "image"
    media_type: str
    data_base64: str


HarnessBlock = Annotated[HarnessTextBlock | HarnessImageBlock, Field(discriminator="type")]


class HarnessToolCall(_Contract):
    id: str
    name: str
    arguments: dict[str, Any]


class HarnessMessage(_Contract):
    """One provider-neutral message of the Cognis transcript, in dialect names.

    ``notice`` is controller text (system or developer role in Cognis). An
    ``assistant`` message in a delta was not written by this harness session.
    """

    role: Literal["user", "assistant", "tool", "notice"]
    content: list[HarnessBlock] = Field(default_factory=list)
    tool_calls: list[HarnessToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    is_error: bool = False


class HarnessCredential(_Contract):
    """Provider credential, shipped per open and kept only in process environment."""

    kind: Literal["api_key", "subscription_token"]
    # Plain text because it crosses the RPC; the key name is on the log redaction list.
    api_key: str = Field(repr=False)


class HarnessConfig(_Contract):
    """Everything fixed when the harness process starts. A change reopens the session."""

    model: str
    effort: str | None = None
    system_prompt: str
    tools: list[HarnessTool] = Field(default_factory=list)
    context_window: int | None = None
    base_url: str | None = None
    max_output_tokens: int | None = None
    # JSON schema the answer must satisfy; only for ephemeral exchanges.
    output_schema: dict[str, Any] | None = None
    # Lifetime of the prompt cache the harness writes; None leaves its own default. Only
    # for an executor that announced ``harness_prompt_cache_ttl``; never on the wire unset.
    prompt_cache_ttl: Literal["5m", "1h"] | None = None

    @model_serializer(mode="wrap")
    def _without_unset_cache_ttl(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("prompt_cache_ttl") is None:
            data.pop("prompt_cache_ttl", None)
        return data


class HarnessTranscriptSource(_Contract):
    """A stored transcript uploaded through ``harness.transcript_part`` beforehand."""

    transfer_id: str
    native_session_id: str
    native_version: str
    # The transcript belongs to another harness session: continue it under a new native
    # session and stream its complete transcript, so the source stays untouched.
    fork: bool = False


class HarnessExchangeRequest(_Contract):
    """One model response of one session.

    ``anchor`` is the response the session must have written last; ``None`` starts a
    new session. ``delta`` is everything in the Cognis transcript after the anchor.
    Without ``transcript`` the executor must hold the session live at ``anchor`` and
    otherwise answers ``session_missing`` before any provider request.
    """

    harness: HarnessKind
    harness_session_id: str
    epoch: int = Field(ge=1)
    config: HarnessConfig
    credential: HarnessCredential
    credential_fingerprint: str
    anchor: str | None = None
    delta: list[HarnessMessage]
    transcript: HarnessTranscriptSource | None = None
    # One-shot requests (titles, evaluators, ``/v1`` clients): the delta is the whole
    # history, no transcript events, closed after the answer also with open tool calls.
    ephemeral: bool = False
    # Compact after the delta was added, instead of answering. The summary comes as a
    # compaction event and as text; the result keeps the request's anchor.
    compact: bool = False
    # Controller state the harness must see again after it compacted by itself.
    after_compaction: list[HarnessMessage] = Field(default_factory=list)


def without_harness_cache_ttl(llm_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return ``llm.complete`` arguments without ``HarnessConfig.prompt_cache_ttl``.

    For an executor, or a controller that forwards to one, that has not announced it.
    """
    request_kwargs = llm_kwargs.get("request_kwargs")
    if not isinstance(request_kwargs, dict):
        return llm_kwargs
    harness = request_kwargs.get(HARNESS_REQUEST_KEY)
    if not isinstance(harness, dict):
        return llm_kwargs
    config = harness.get("config")
    if not isinstance(config, dict) or "prompt_cache_ttl" not in config:
        return llm_kwargs
    config = {key: value for key, value in config.items() if key != "prompt_cache_ttl"}
    return {
        **llm_kwargs,
        "request_kwargs": {**request_kwargs, HARNESS_REQUEST_KEY: {**harness, "config": config}},
    }


class HarnessTranscriptEvent(_Contract):
    """Opaque native transcript entries, in order. Persist verbatim, never interpret."""

    type: Literal["transcript"] = "transcript"
    subpath: str | None = None
    entries: list[dict[str, Any]]


class HarnessCompactionEvent(_Contract):
    type: Literal["compaction"] = "compaction"
    trigger: Literal["auto", "manual"]
    summary: str
    tokens_before: int | None = None
    tokens_after: int | None = None


class HarnessRateLimitEvent(_Contract):
    type: Literal["rate_limit"] = "rate_limit"
    status: str
    window: str | None = None
    utilization: float | None = None
    resets_at: int | None = None


class HarnessUsageEvent(_Contract):
    """Tokens the harness spent beside the answer, such as its own compaction.

    Sent as soon as that work is done. A stopped stream may not deliver it, so the
    ``llm.cancel`` reply repeats it; the controller books each ``id`` once.
    ``usage`` is the provider's usage object in the harness's usage profile.
    """

    type: Literal["usage"] = "usage"
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    usage: dict[str, Any]


HarnessEvent = Annotated[
    HarnessTranscriptEvent | HarnessCompactionEvent | HarnessRateLimitEvent | HarnessUsageEvent,
    Field(discriminator="type"),
]


class HarnessExchangeResult(_Contract):
    """Terminal state of a successful exchange.

    The executor sends it only after every transcript entry up to and including
    this response was streamed (``transcript_complete``), so a controller that
    stores the entries before it releases the tool calls can always resume.
    """

    anchor: str
    native_session_id: str
    native_version: str
    transcript_complete: bool
    open_tool_calls: list[str] = Field(default_factory=list)


class HarnessErrorCode(StrEnum):
    """Failures the controller acts on. All but ``PROVIDER`` precede any provider request.

    The value is ``code`` of the ``response_error`` payload in the terminal chunk. One
    exception: ``STALE_EPOCH`` also ends a running exchange that a newer epoch took over.
    """

    SESSION_MISSING = "harness_session_missing"
    STALE_EPOCH = "harness_stale_epoch"
    CAPACITY = "harness_capacity"
    NOT_INSTALLED = "harness_not_installed"
    INSTALLING = "harness_installing"
    VERSION_MISMATCH = "harness_version_mismatch"
    PROVIDER = "harness_provider"


class HarnessPrepareRequest(_Contract):
    """``harness.prepare``: install in the background; answers with the current status."""

    harness: HarnessKind


class HarnessTranscriptPart(_Contract):
    """``harness.transcript_part``: the next bytes of one uploaded transcript.

    The parts of a ``transfer_id`` arrive in order. Concatenated per ``subpath`` they are
    JSON Lines, one entry of a :class:`HarnessTranscriptEvent` per line; a line may span parts.
    """

    transfer_id: str = Field(min_length=1, max_length=128)
    index: int = Field(ge=0)
    subpath: str | None = None
    data_base64: str = Field(repr=False)
    # Of the raw bytes of this part.
    sha256: str
    last: bool = False


class HarnessCloseRequest(_Contract):
    """``harness.close``: end a live session. A newer epoch than the live one also ends it."""

    harness_session_id: str
    epoch: int = Field(ge=1)


class HarnessRuntimeState(StrEnum):
    ABSENT = "absent"
    INSTALLING = "installing"
    READY = "ready"
    FAILED = "failed"
    DISABLED = "disabled"


class HarnessRuntimeStatus(_Contract):
    """Content-free runtime facts an executor reports per harness."""

    state: HarnessRuntimeState
    version: str | None = None
    error_code: str | None = None
    live_sessions: int = 0
    max_sessions: int = 0


class HarnessRuntimeConfig(_Contract):
    """Executor setting ``harness_runtime``."""

    auto_install: bool = True
    # Existing installations for networks without internet access.
    claude_code_path: str | None = None
    codex_path: str | None = None
    max_sessions: int = Field(default=8, ge=1, le=256)
    idle_seconds: int = Field(default=600, ge=30, le=86_400)
