"""Codex adapter, on the Codex app-server.

One exchange is one model response, but Codex runs whole turns: it sends the next request
as soon as it has every tool result. The Cognis tools are dynamic tools, whose calls Codex
sends to its client; they stay unanswered until Cognis delivers their results. A response
Codex would follow up on its own is cut: the process is killed after it.

Codex would also compact by itself in the middle of a turn, where nobody can add the
controller's state before the next request. So this adapter compacts a little earlier, and
stops Codex if it starts anyway.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, NoReturn

from cognis.executor.harness.adapter import (
    ExchangeSink,
    HarnessProviderError,
    Outcome,
    SessionSpec,
    Turn,
    without_credentials,
)
from cognis.executor.harness.codex_history import (
    CodexHistory,
    estimated_tokens,
    input_blocks,
    input_items,
    tool_specification,
)
from cognis.executor.harness.codex_process import CodexProcess, CodexRequestError
from cognis.executor.harness.install import CODEX_RELEASE
from cognis.executor.harness.messages import HOST_NOTE, split_delta
from cognis.executor.harness.process import network_environment
from cognis.logging import get_logger
from cognis.providers.llm.errors import MidStreamErrorCategory
from cognis.providers.llm.harness_contracts import (
    HarnessCompactionEvent,
    HarnessMessage,
    HarnessRateLimitEvent,
    HarnessTextBlock,
    HarnessTranscriptEvent,
    HarnessUsageEvent,
)

logger = get_logger(__name__)

_START_SECONDS = 60.0
_TURN_END_SECONDS = 2.0
_WORKING_DIRECTORY = "/"
_API_URL = "https://api.openai.com/v1"
_SUBSCRIPTION_URL = "https://chatgpt.com/backend-api/codex"
_KEY_VARIABLE = "COGNIS_CODEX_API_KEY"

# Share of the context window at which the adapter compacts; Codex itself does at 95%.
_COMPACT_AT = 0.9
# Codex reports 95% of the window as usable.
_REPORTED_WINDOW = 0.95

_CONFIG = """\
model_provider = "cognis"
model_reasoning_summary = "auto"
web_search = "disabled"
check_for_update_on_startup = false
project_doc_max_bytes = 0
# Cognis already limited the results.
tool_output_token_limit = 10000000
# Leaves only the hard limit at 95% of the context window.
model_auto_compact_token_limit = 1000000000
model_auto_compact_token_limit_scope = "body_after_prefix"
{more}
[history]
persistence = "none"

[analytics]
enabled = false

[feedback]
enabled = false

# Nothing here adds a tool to an isolated thread, but some of it uses the network.
[features]
apps = false
goals = false
hooks = false
image_generation = false
multi_agent = false
plugins = false
remote_plugin = false
shell_snapshot = false
shell_tool = false

[model_providers.cognis]
name = "Cognis"
base_url = {base_url}
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
supports_websockets = false
{credential}
"""

_INCOMPLETE = re.compile(r"Incomplete response returned, reason: (\w+)")
_START_AGAIN = "retry starting the thread"
_TOKEN_REQUEST = "account/chatgptAuthTokens/refresh"
_WINDOWS = {300: "five_hour", 10_080: "seven_day"}
_CATEGORIES = {
    "contextWindowExceeded": MidStreamErrorCategory.CONTEXT_OVERFLOW,
    "usageLimitExceeded": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "apiKeySpendLimitExceeded": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "projectSpendLimitExceeded": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "organizationSpendLimitExceeded": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "gatewaySpendLimitExceeded": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "rateLimitExceeded": MidStreamErrorCategory.RATE_LIMIT,
    "policyCapacityUnavailable": MidStreamErrorCategory.PROVIDER_5XX,
    "serverOverloaded": MidStreamErrorCategory.PROVIDER_5XX,
    "internalServerError": MidStreamErrorCategory.PROVIDER_5XX,
    "unauthorized": MidStreamErrorCategory.AUTHENTICATION,
    "badRequest": MidStreamErrorCategory.INVALID_REQUEST,
    "modelNotFound": MidStreamErrorCategory.INVALID_REQUEST,
    "inferenceHookDenied": MidStreamErrorCategory.INVALID_REQUEST,
    "cyberPolicy": MidStreamErrorCategory.CONTENT_POLICY,
    "bioPolicy": MidStreamErrorCategory.CONTENT_POLICY,
    "misalignmentPolicyViolation": MidStreamErrorCategory.CONTENT_POLICY,
    "other": MidStreamErrorCategory.INVALID_REQUEST,
}


@dataclass(slots=True)
class _Response:
    """The model response that is streaming."""

    id: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    # Text of the message that is not complete yet.
    text: str = ""

    @property
    def call_ids(self) -> list[str]:
        return [call["call_id"] for call in self.calls]


class CodexAdapter:
    """Opens Codex sessions."""

    release = CODEX_RELEASE
    usage_profile: Literal["openai", "anthropic"] = "openai"

    def open(self, spec: SessionSpec) -> CodexSession:
        """Create a session; its process starts with the first exchange."""

        return CodexSession(spec)


class CodexSession:
    """One Codex thread, and the app-server process that runs it."""

    def __init__(self, spec: SessionSpec) -> None:
        self._spec = spec
        # The thread ID changes with every process, so the session has an ID of its own.
        self.native_session_id = (
            spec.native_session_id
            if spec.native_session_id is not None and not spec.fork
            else str(uuid.uuid4())
        )
        self._history: CodexHistory | None = None
        self._process: CodexProcess | None = None
        self._thread_id = ""
        self._ended = False
        # Unanswered requests of Codex, by call ID.
        self._held: dict[str, Any] = {}
        # Calls whose results were just delivered.
        self._delivered: set[str] = set()
        # Items that came from here. Codex may announce them like those of the model.
        self._injected: set[str] = set()
        self._token_rejected = False
        self._resets_at: int | None = None
        self._compactions: list[HarnessCompactionEvent] = []
        self._reported_tokens = 0
        self._window: int | None = None

    @property
    def alive(self) -> bool:
        """Whether the process waits for the next exchange."""

        return self._process is not None and self._process.is_ready() and not self._ended

    def accepts(self, turn: Turn) -> bool:
        """Whether the live process can take ``turn``."""

        if turn.compact:
            return not turn.delta and not self._held
        results = [m.tool_call_id for m in turn.delta if m.role == "tool"]
        return sorted(map(str, results)) == sorted(self._held) and all(
            m.role != "assistant" for m in turn.delta
        )

    async def exchange(self, turn: Turn, sink: ExchangeSink) -> Outcome:
        """Deliver ``turn`` and stream one answer, or compact."""

        self._compactions = []
        try:
            if self._history is None:
                self._history = await self._load()
            if turn.compact:
                return await self._compact(self._history, turn, sink)
            before = self._history.copy()
            try:
                await self._deliver(self._history, turn, sink)
                return await self._answer(self._history, sink)
            except _ContextFull:
                if self._compactions:
                    raise
                # Codex would answer without the controller's state. Compact here instead,
                # from what was there before this exchange.
                await self._stop()
                self._history = before
                await self._deliver(self._history, turn, sink, compact=True)
                return await self._answer(self._history, sink)
        except _ContextFull as exc:
            raise HarnessProviderError(
                "The compacted conversation is still too long",
                category=MidStreamErrorCategory.CONTEXT_OVERFLOW,
                native_compaction_failed=True,
            ) from exc
        except ConnectionError as exc:
            raise _ended() from exc

    async def close(self) -> None:
        """Kill the process."""

        self._ended = True
        if self._process is not None:
            await self._process.close()

    # Start and delivery

    async def _load(self) -> CodexHistory:
        if not self._spec.transcript:
            return CodexHistory()
        history = await asyncio.to_thread(CodexHistory.load, self._spec.transcript[None])
        if self._spec.fork:
            history.report_everything()
        return history

    async def _deliver(
        self, history: CodexHistory, turn: Turn, sink: ExchangeSink, *, compact: bool = False
    ) -> None:
        """Bring the thread to the end of ``turn`` and make Codex answer."""

        past, new = split_delta(turn.delta)
        compact = compact or self._is_full(history, turn.delta)
        if self._held and not compact:
            added = input_items(m for m in turn.delta if m.role != "tool")
            # First, so that they join the running turn behind the results.
            await self._inject(history, added)
            sink.request_sent()
            for message in past:
                if message.role == "tool":
                    await self._result(str(message.tool_call_id), message)
            return
        history.add_messages(past)
        history.settle()
        if self._held:
            # Codex would continue the turn right after the last result.
            await self._stop()
        if self._process is None:
            await self._start(history)
        if compact and history.items:
            await self._summarise(history, sink)
            new = [*turn.after_compaction, *new]
        await self._inject(history, input_items(new))
        sink.request_sent()
        # The input is in the thread already. As the input of a turn it would have to be
        # one user message, and shorter than a limit of Codex.
        await self._request(
            "turn/start",
            threadId=self._thread_id,
            input=[],
            outputSchema=self._spec.config.output_schema,
        )

    def _is_full(self, history: CodexHistory, delta: list[HarnessMessage]) -> bool:
        window = self._spec.config.context_window or self._window or history.window
        if window is None:
            return False
        return history.tokens + estimated_tokens(delta) >= window * _COMPACT_AT

    async def _inject(self, history: CodexHistory, items: list[dict[str, Any]]) -> None:
        if items:
            await self._add(items)
            history.append(*items)

    async def _add(self, items: list[dict[str, Any]]) -> None:
        self._injected |= {item["id"] for item in items}
        await self._request("thread/inject_items", threadId=self._thread_id, items=items)

    async def _result(self, call_id: str, message: HarnessMessage) -> None:
        assert self._process is not None
        self._delivered.add(call_id)
        await self._process.respond(
            self._held.pop(call_id),
            {
                "contentItems": [
                    {"type": "inputText", "text": block["text"]}
                    if block["type"] == "input_text"
                    else {"type": "inputImage", "imageUrl": block["image_url"]}
                    for block in input_blocks(message.content)
                ],
                "success": not message.is_error,
            },
        )

    # Process

    async def _start(self, history: CodexHistory) -> None:
        """Start a process and a thread that continues ``history``."""

        config = self._spec.config
        home = self._spec.directory
        (home / "config.toml").write_text(self._configuration(), encoding="utf-8")
        environment = network_environment() | {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(home),
            "TMPDIR": str(home),
            "CODEX_HOME": str(home),
        }
        if self._spec.credential.kind == "api_key":
            environment[_KEY_VARIABLE] = self._spec.credential.api_key
        self._process = CodexProcess(
            [str(self._spec.installation.binary)], environment, _WORKING_DIRECTORY, self._on_exit
        )
        try:
            async with asyncio.timeout(_START_SECONDS):
                await self._process.connect()
                await self._request(
                    "initialize",
                    clientInfo={"name": "cognis", "title": "Cognis", "version": "1"},
                    capabilities={"experimentalApi": True},
                )
                await self._process.notify("initialized")
                if self._spec.credential.kind == "subscription_token":
                    await self._sign_in(self._spec.credential.api_key)
                started = await self._start_thread(
                    model=config.model,
                    cwd=_WORKING_DIRECTORY,
                    ephemeral=True,
                    # No execution environment and no tools but these.
                    environments=[],
                    isolatedDynamicTools=True,
                    dynamicTools=[tool_specification(tool) for tool in config.tools],
                    baseInstructions=f"{config.system_prompt}\n\n{HOST_NOTE}",
                    developerInstructions="",
                    experimentalRawEvents=True,
                )
                self._thread_id = started["thread"]["id"]
                if history.items:
                    await self._add(history.items)
        except TimeoutError as exc:
            raise HarnessProviderError("Codex did not start in time") from exc

    def _configuration(self) -> str:
        """Build the configuration file. It names the variable with the key, never the key."""

        config = self._spec.config
        more = ""
        if config.effort:
            more += f"model_reasoning_effort = {json.dumps(config.effort)}\n"
        if config.context_window:
            more += f"model_context_window = {config.context_window}\n"
        subscription = self._spec.credential.kind == "subscription_token"
        url = config.base_url or (_SUBSCRIPTION_URL if subscription else _API_URL)
        return _CONFIG.format(
            more=more,
            base_url=json.dumps(url),
            credential=(
                "requires_openai_auth = true" if subscription else f'env_key = "{_KEY_VARIABLE}"'
            ),
        )

    async def _sign_in(self, token: str) -> None:
        """Hand a ChatGPT access token to the process, which keeps it in memory."""

        await self._request(
            "account/login/start",
            type="chatgptAuthTokens",
            accessToken=token,
            chatgptAccountId=_account_id(token),
        )

    async def _start_thread(self, **params: Any) -> dict[str, Any]:
        while True:
            try:
                return await self._request("thread/start", **params)
            except HarnessProviderError as exc:
                # Codex applies a sign-in in the background and refuses a thread that starts
                # meanwhile. The caller limits the time.
                if _START_AGAIN not in str(exc):
                    raise
            await asyncio.sleep(0.1)

    async def _stop(self) -> None:
        """End the process, but not the session."""

        assert self._process is not None
        await self._process.close()
        self._process = None
        self._held, self._delivered = {}, set()

    def _on_exit(self) -> None:
        if not self._ended:
            self._ended = True
            self._spec.on_exit()

    async def _request(self, method: str, **params: Any) -> dict[str, Any]:
        assert self._process is not None
        try:
            return await self._process.request(method, **params)
        except CodexRequestError as exc:
            # Codex names the rejected field or tool, never the conversation.
            raise HarnessProviderError(
                f"Codex refused {method}: {without_credentials(str(exc), self._spec.credential)}",
                category=MidStreamErrorCategory.INVALID_REQUEST,
            ) from exc

    # Answers

    async def _answer(self, history: CodexHistory, sink: ExchangeSink) -> Outcome:
        """Stream one model response.

        The first complete one is the answer, whatever happens to a further request of Codex.
        """

        response = _Response()
        cut = False
        turn_end: float | None = None
        while True:
            try:
                # Without calls Codex ends the turn right after the response, unless the
                # model asked to go on. Codex does not tell, and its next request may stay
                # silent for long.
                async with asyncio.timeout_at(turn_end):
                    message = await self._next(sink)
            except TimeoutError:
                cut = True
                break
            except (HarnessProviderError, ConnectionError):
                if response.id is None:
                    raise
                cut = True
                break
            method, params = message["method"], message["params"]
            compacts = _is_compaction(message, "item/started")
            if response.id is not None and (compacts or _is_answer(message)):
                cut = True
                break
            if compacts:
                raise _ContextFull
            if method == "rawResponseItem/completed":
                self._record(history, response, params["item"], sink)
            elif method == "rawResponse/completed":
                response.id = params["responseId"]
                response.usage = _usage(params)
                sink.observe(
                    {
                        "type": "response.completed",
                        "response": {"id": response.id, "usage": response.usage},
                    }
                )
                if not response.calls:
                    turn_end = asyncio.get_running_loop().time() + _TURN_END_SECONDS
                if any(not self._can_hold(call) for call in response.calls):
                    cut = True
                    break
            elif method == "turn/completed":
                if response.id is not None:
                    cut = params["turn"]["status"] != "completed"
                    break
                reason = self._finish_failed(history, response, params["turn"])
                if reason is not None:
                    await self.close()
                    return self._outcome(history, response, reason, sink)
                break
            else:
                _stream(response, method, params, sink)
            if response.id and response.calls and set(response.call_ids) <= set(self._held):
                break
        if response.id is None:
            raise HarnessProviderError("Codex ended the turn without an answer")
        if total := response.usage.get("total_tokens"):
            history.measured(total, self._window)
        if cut:
            await self.close()
        return self._outcome(history, response, None, sink)

    def _outcome(
        self, history: CodexHistory, response: _Response, reason: str | None, sink: ExchangeSink
    ) -> Outcome:
        self._report(history, sink)
        return Outcome(
            response_id=response.id or f"response-{uuid.uuid4().hex}",
            finish_reason=reason or ("tool_calls" if response.calls else "stop"),
            usage=_compatible_usage(response.usage),
            transcript_complete=True,
            open_tool_calls=response.call_ids,
        )

    def _record(
        self, history: CodexHistory, response: _Response, item: dict[str, Any], sink: ExchangeSink
    ) -> None:
        """Take over an item of the thread, unless it came from here or answers itself."""

        item.pop("internal_chat_message_metadata_passthrough", None)
        if item.get("role") in {"user", "developer"} or item.get("id") in self._injected:
            return
        if item["type"] == "function_call_output":
            if item["call_id"] in self._delivered:
                self._delivered.remove(item["call_id"])
                history.append(item)
            return
        history.append(item)
        if item["type"] == "message":
            response.text = ""
        elif item["type"] == "function_call":
            sink.tool_call(
                len(response.calls),
                call_id=item["call_id"],
                name=item["name"],
                arguments=item["arguments"],
            )
            response.calls.append(item)

    def _can_hold(self, call: dict[str, Any]) -> bool:
        """Whether Codex sends the call to us instead of answering it with an error."""

        if call["name"] not in {tool.name for tool in self._spec.config.tools}:
            return False
        try:
            json.loads(call["arguments"])
        except ValueError:
            return False
        return True

    def _finish_failed(
        self, history: CodexHistory, response: _Response, turn: dict[str, Any]
    ) -> str | None:
        """Return the finish reason of a response that was cut short; raise for errors."""

        if turn["status"] == "completed":
            return None
        error = turn.get("error") or {}
        text = str(error.get("message") or "")
        incomplete = _INCOMPLETE.search(text)
        if incomplete is None:
            self._raise(error)
        if response.text:
            history.add_messages(
                [HarnessMessage(role="assistant", content=[HarnessTextBlock(text=response.text)])]
            )
        return "length" if incomplete.group(1) == "max_output_tokens" else "content_filter"

    # Compaction

    async def _compact(self, history: CodexHistory, turn: Turn, sink: ExchangeSink) -> Outcome:
        """Let Codex summarise the session."""

        history.add_messages(turn.delta)
        history.settle()
        if self._process is None:
            await self._start(history)
        await self._summarise(history, sink, trigger="manual")
        await self._inject(history, input_items(turn.after_compaction))
        self._report(history, sink)
        sink.text(self._compactions[-1].summary)
        return Outcome(
            response_id=turn.compaction_anchor(),
            finish_reason="stop",
            usage={},
            transcript_complete=True,
        )

    async def _summarise(
        self,
        history: CodexHistory,
        sink: ExchangeSink,
        trigger: Literal["auto", "manual"] = "auto",
    ) -> None:
        """Compact the idle thread and continue in a new one.

        Codex does not tell what it kept. A thread made from the history that is reported
        here is the same one that a reopened session gets.
        """

        summary, done, before = "", False, history.tokens
        sink.request_sent()
        await self._request("thread/compact/start", threadId=self._thread_id)
        while (message := await self._next(sink))["method"] != "turn/completed":
            params = message["params"]
            if message["method"] == "rawResponseItem/completed":
                item = params["item"]
                if item.get("role") == "assistant" and item.get("id") not in self._injected:
                    summary = "".join(part.get("text", "") for part in item["content"])
            elif message["method"] == "rawResponse/completed":
                # Booked now: the answer that follows may still fail.
                # The provider's own usage object: the OpenAI usage profile counts
                # cached tokens as part of the input.
                if usage := _usage(params):
                    sink.event(HarnessUsageEvent(usage=usage))
            elif _is_compaction(message, "item/completed"):
                done = True
        turn = message["params"]["turn"]
        if turn["status"] != "completed" or not done:
            self._raise(turn.get("error") or {}, compacting=True)
        history.compacted(summary)
        history.measured(self._reported_tokens, self._window)
        self._compactions.append(
            HarnessCompactionEvent(
                trigger=trigger,
                summary=summary,
                tokens_before=before,
                tokens_after=history.tokens,
            )
        )
        await self._stop()
        await self._start(history)

    # Shared

    async def _next(self, sink: ExchangeSink) -> dict[str, Any]:
        """Return the next message that is not handled the same way everywhere."""

        assert self._process is not None
        while True:
            message = await self._process.messages.get()
            if message is None:
                raise _ended()
            method, params = message["method"], message.get("params") or {}
            if method == "item/tool/call":
                self._held[params["callId"]] = message["id"]
                # The caller may wait for exactly this call.
                return message
            if "id" in message:
                # A new ChatGPT token comes with the next exchange, not in the middle of one:
                # the controller decides about the rejected request first.
                self._token_rejected |= method == _TOKEN_REQUEST
                await self._process.refuse(message["id"], "Not available")
            elif method == "account/rateLimits/updated":
                self._limits(params["rateLimits"], sink)
            elif method == "thread/tokenUsage/updated":
                usage = params["tokenUsage"]
                reported = usage.get("modelContextWindow")
                self._reported_tokens = usage["last"]["totalTokens"]
                if reported:
                    self._window = round(reported / _REPORTED_WINDOW)
            else:
                return message

    def _limits(self, limits: dict[str, Any], sink: ExchangeSink) -> None:
        resets = []
        for window in (limits.get("primary"), limits.get("secondary")):
            if not window:
                continue
            rejected = window["usedPercent"] >= 100
            minutes = window.get("windowDurationMins")
            if rejected and window.get("resetsAt"):
                resets.append(window["resetsAt"])
            sink.event(
                HarnessRateLimitEvent(
                    status="rejected" if rejected else "allowed",
                    window=_WINDOWS.get(minutes, f"{minutes}_minutes" if minutes else None),
                    utilization=window["usedPercent"] / 100,
                    resets_at=window.get("resetsAt"),
                )
            )
        self._resets_at = max(resets, default=None)

    def _report(self, history: CodexHistory, sink: ExchangeSink) -> None:
        """Report the transcript, then the compactions in it."""

        if history.unreported:
            sink.event(HarnessTranscriptEvent(entries=history.unreported))
            history.unreported = []
        for compaction in self._compactions:
            sink.event(compaction)

    def _raise(self, error: dict[str, Any], *, compacting: bool = False) -> NoReturn:
        """Raise the error of a failed turn in the categories of Cognis."""

        text = str(error.get("message") or "Codex could not complete the request")
        info = error.get("codexErrorInfo") or "other"
        kind, status = (info, None) if isinstance(info, str) else next(iter(info.items()))
        if isinstance(status, dict):
            status = status.get("httpStatusCode")
        if status in {401, 403} or (kind == "other" and self._token_rejected):
            category = MidStreamErrorCategory.AUTHENTICATION
        elif status == 429:
            category = MidStreamErrorCategory.RATE_LIMIT
        elif status is not None and status >= 500:
            category = MidStreamErrorCategory.PROVIDER_5XX
        elif status is not None:
            category = MidStreamErrorCategory.INVALID_REQUEST
        else:
            # What is left are lost connections.
            category = _CATEGORIES.get(kind, MidStreamErrorCategory.CONNECTION)
        wait = None
        if category in {MidStreamErrorCategory.RATE_LIMIT, MidStreamErrorCategory.QUOTA_EXHAUSTED}:
            wait = _seconds_to_wait(text)
            if wait is None and self._resets_at is not None:
                wait = max(0.0, self._resets_at - time.time())
        raise HarnessProviderError(
            without_credentials(text, self._spec.credential),
            category=category,
            retry_after_seconds=wait,
            # Also after a compaction of this exchange: another one would not help.
            native_compaction_failed=(compacting or bool(self._compactions))
            and category is MidStreamErrorCategory.CONTEXT_OVERFLOW,
        )


def _stream(response: _Response, method: str, params: dict[str, Any], sink: ExchangeSink) -> None:
    if method == "item/agentMessage/delta":
        response.text += params["delta"]
        sink.text(params["delta"])
    elif method == "item/reasoning/summaryTextDelta":
        sink.reasoning(params["delta"])
    elif method == "item/reasoning/summaryPartAdded" and params["summaryIndex"]:
        sink.reasoning("\n\n")


def _ended() -> HarnessProviderError:
    return HarnessProviderError(
        "Codex ended unexpectedly", category=MidStreamErrorCategory.CONNECTION
    )


class _ContextFull(Exception):  # noqa: N818 - a signal inside this module
    """Codex began to compact by itself."""


def _is_compaction(message: dict[str, Any], method: str) -> bool:
    if message["method"] != method:
        return False
    kind: str = message["params"]["item"]["type"]
    return kind == "contextCompaction"


def _is_answer(message: dict[str, Any]) -> bool:
    """Whether a message can only come from another model response."""

    return message["method"] in {
        "item/agentMessage/delta",
        "item/reasoning/summaryTextDelta",
        "rawResponse/completed",
    } or (
        message["method"] == "rawResponseItem/completed"
        and message["params"]["item"]["type"] in {"message", "reasoning", "function_call"}
    )


def _usage(params: dict[str, Any]) -> dict[str, Any]:
    """Return the usage object as the provider sent it."""

    return dict((params.get("usageMetadata") or {}).get("metadata") or {})


def _compatible_usage(usage: dict[str, Any]) -> dict[str, Any]:
    """Add the names that chat completions use to a Responses usage object."""

    if not usage:
        return {}
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    thinking = (usage.get("output_tokens_details") or {}).get("reasoning_tokens") or 0
    return {
        **usage,
        "prompt_tokens": usage["input_tokens"],
        "completion_tokens": usage["output_tokens"],
        "cached_tokens": cached,
        "reasoning_tokens": thinking,
    }


def _seconds_to_wait(text: str) -> float | None:
    """Find the end of a rate limit in the text of Codex, which is the only place for it."""

    if found := re.search(r"[Tt]ry again in ([\d.]+) ?(ms|s)", text):
        return float(found.group(1)) / (1000 if found.group(2) == "ms" else 1)
    if found := re.search(r"[Tt]ry again at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC", text):
        moment = datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        return max(0.0, moment.timestamp() - time.time())
    return None


def _account_id(token: str) -> str:
    """Read the ChatGPT account from an access token."""

    with contextlib.suppress(ValueError, KeyError, IndexError, TypeError, binascii.Error):
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(claims["https://api.openai.com/auth"]["chatgpt_account_id"])
    raise HarnessProviderError(
        "The subscription token is not a ChatGPT access token",
        category=MidStreamErrorCategory.AUTHENTICATION,
    )
