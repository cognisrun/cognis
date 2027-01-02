"""Claude Code adapter.

One exchange is one model response, but Claude Code runs whole turns: it answers tool
results, retries an answer cut by the output limit, and reports errors of unknown tools
by itself. So tool calls stay open in MCP handlers until Cognis delivers their results,
and a response Claude Code would follow up on its own is cut: the process is killed and
the response is written to the transcript here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from cognis.executor.harness.adapter import (
    ExchangeSink,
    HarnessProviderError,
    Outcome,
    SessionSpec,
    Turn,
    without_credentials,
)
from cognis.executor.harness.claude_process import ClaudeProcess, load_sdk
from cognis.executor.harness.claude_transcript import (
    PROJECT_KEY,
    WORKING_DIRECTORY,
    TranscriptPosition,
    TranscriptWriter,
    message_blocks,
    native_blocks,
    read_transcript,
    write_transcript,
)
from cognis.executor.harness.install import CLAUDE_CODE_RELEASE
from cognis.executor.harness.messages import HOST_NOTE, plain_text, split_delta
from cognis.executor.harness.process import network_environment
from cognis.executor.harness.tasks import in_thread
from cognis.logging import get_logger
from cognis.providers.llm.anthropic.transport import compat_usage, map_stop_reason
from cognis.providers.llm.errors import MidStreamErrorCategory
from cognis.providers.llm.harness_contracts import (
    HarnessCompactionEvent,
    HarnessCredential,
    HarnessMessage,
    HarnessRateLimitEvent,
    HarnessTranscriptEvent,
    HarnessUsageEvent,
)

logger = get_logger(__name__)

# Claude Code replaces hook text above 10,000 characters by a file reference.
_HOOK_CHARS = 9_500
# Every hook of an event contributes its own text, so longer text is spread over several.
_AFTER_COMPACTION_HOOKS = 40
_TRANSCRIPT_SECONDS = 15.0
_COMPACTION_SECONDS = 1.0
_START_SECONDS = 60.0
# The smallest auto-compact window Claude Code accepts; it raises a smaller one to this.
_MIN_COMPACT_WINDOW = 100_000
# Claude Code saves a tool result above this many characters to a file the model cannot
# open (it has no tools of its own); Cognis limits every result far below it.
MCP_RESULT_MAX_CHARS = 500_000

_CONTINUE = "Continue."
# With an output schema Claude Code adds this tool and expects the answer as its arguments.
_STRUCTURED_OUTPUT = "StructuredOutput"

_FIXED_ENV = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
    # Plain tool names instead of mcp__<server>__<name>.
    "CLAUDE_AGENT_SDK_MCP_NO_PREFIX": "1",
    # Cognis owns retries, fallbacks and tool deadlines.
    "CLAUDE_CODE_MAX_RETRIES": "0",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
    "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "0",
    "MCP_TOOL_TIMEOUT": "2000000000",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    # Cognis owns prompt, memory, skills and tool selection.
    "ENABLE_TOOL_SEARCH": "false",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1",
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_UPDATES": "1",
    # A resumed session continues the turn of its last result or user message.
    "CLAUDE_CODE_RESUME_SHOWS_CUT_OFF_CALLS": "1",
}
_SETTINGS = {"attribution": {"commit": "", "pr": ""}, "includeGitInstructions": False}

_USAGE_KEYS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
}
_ERROR_CATEGORIES = {
    "authentication_failed": MidStreamErrorCategory.AUTHENTICATION,
    "billing_error": MidStreamErrorCategory.QUOTA_EXHAUSTED,
    "rate_limit": MidStreamErrorCategory.RATE_LIMIT,
    "invalid_request": MidStreamErrorCategory.INVALID_REQUEST,
}


@dataclass(slots=True)
class _Response:
    """The model response that is streaming."""

    id: str
    model: str
    usage: dict[str, Any]
    blocks: dict[int, dict[str, Any]] = field(default_factory=dict)
    arguments: dict[int, str] = field(default_factory=dict)
    stop_reason: str | None = None
    # Index of the block with the answer that follows an output schema.
    structured: int | None = None
    complete: bool = False

    @property
    def calls(self) -> list[str]:
        return [block["id"] for block in self.blocks.values() if block["type"] == "tool_use"]

    @property
    def content(self) -> list[dict[str, Any]]:
        """The blocks Claude Code writes to its transcript."""

        return [b for _, b in sorted(self.blocks.items()) if b["type"] != "text" or b["text"]]


class ClaudeAdapter:
    """Opens Claude Code sessions."""

    release = CLAUDE_CODE_RELEASE
    usage_profile: Literal["openai", "anthropic"] = "anthropic"

    def open(self, spec: SessionSpec) -> ClaudeSession:
        """Create a session; its process starts with the first exchange."""

        return ClaudeSession(spec)


class ClaudeSession:
    """One Claude Code process."""

    def __init__(self, spec: SessionSpec) -> None:
        if spec.native_session_id is not None:
            # It becomes part of a path and of the command line.
            uuid.UUID(spec.native_session_id)
        self._spec = spec
        self._resumes = bool(spec.transcript)
        self.native_session_id = (
            spec.native_session_id
            if spec.native_session_id is not None and not spec.fork
            else str(uuid.uuid4())
        )
        self._process: ClaudeProcess | None = None
        self._client: Any = None
        self._sdk: Any = None
        self._pump: asyncio.Task[None] | None = None
        self._ended = False
        self._messages: asyncio.Queue[Any] = asyncio.Queue()
        # Transcript entries that were not reported yet, in native order.
        self._entries: list[dict[str, Any]] = []
        self._entries_changed = asyncio.Event()
        self._position = TranscriptPosition()
        self._results: dict[str, asyncio.Future[Any]] = {}
        self._open_calls: list[str] = []
        # Text for the next hook that can add context.
        self._context: str | None = None
        self._hold_turn = False
        self._after_compaction: list[str] = []
        self._summaries: list[str] = []
        self._boundaries: list[dict[str, Any]] = []
        self._accounted = dict.fromkeys(_USAGE_KEYS, 0)

    @property
    def alive(self) -> bool:
        """Whether the process waits for the next exchange."""

        return self._process is not None and self._process.is_ready() and not self._ended

    def accepts(self, turn: Turn) -> bool:
        """Whether the live process can take ``turn``."""

        if turn.compact:
            return not turn.delta and not self._open_calls
        results = [m.tool_call_id for m in turn.delta if m.role == "tool"]
        return sorted(map(str, results)) == sorted(self._open_calls) and all(
            m.role != "assistant" for m in turn.delta
        )

    async def exchange(self, turn: Turn, sink: ExchangeSink) -> Outcome:
        """Deliver ``turn`` and stream one answer, or compact."""

        self._after_compaction = _split_text(
            "\n\n".join(plain_text(message) for message in turn.after_compaction)
        )
        self._summaries, self._boundaries = [], []
        if self._process is None:
            position, begin = await self._start(turn)
        else:
            position, begin = self._position.copy(), len(self._entries)
            if not turn.compact:
                await self._deliver(turn)
        if turn.compact:
            return await self._compact(turn, sink, begin)
        return await self._answer(turn, sink, position, begin)

    async def close(self) -> None:
        """Kill the process."""

        self._ended = True
        if self._process is not None:
            await self._process.close()
        if self._client is not None:
            # The process is gone; this only ends the SDK's own tasks.
            with contextlib.suppress(Exception):
                async with asyncio.timeout(5):
                    await self._client.disconnect()
        if self._pump is not None:
            self._pump.cancel()
            await asyncio.wait({self._pump})
        for future in self._results.values():
            future.cancel()

    # Start and delivery

    async def _start(self, turn: Turn) -> tuple[TranscriptPosition, int]:
        """Start the process with everything a prompt cannot carry in the transcript.

        Returns the transcript position before ``turn`` and the number of unreported
        entries that belong to it.
        """

        entries: list[dict[str, Any]] = []
        if self._resumes:
            entries = await asyncio.to_thread(read_transcript, self._spec.transcript[None])
        if self._spec.fork:
            entries = [
                {**entry, "sessionId": self.native_session_id} if "sessionId" in entry else entry
                for entry in entries
            ]
            self._entries = [*entries]
        begin = len(self._entries)
        self._position = TranscriptPosition(entries)
        before = self._position.copy()

        writer = self._writer(self._position)
        history, tail = split_delta(turn.delta)
        prompt: list[dict[str, Any]] | None = None
        if turn.compact:
            writer.add_messages(turn.delta)
            self._hold_turn = self._position.role == "user"
            if self._hold_turn and tail:
                # Claude Code would take a final user message back as the prompt it
                # is asked to hold, and drop it.
                writer.add_notice("The conversation is compacted before it continues.")
        else:
            writer.add_messages(history)
            self._context, blocks = _compose(tail)
            if self._position.role == "user":
                # An unfinished turn. A normal prompt would make Claude Code answer it
                # with an invented message first, so the turn itself is resumed.
                if blocks:
                    writer.add_input(blocks)
            else:
                prompt = blocks or _marked(self._take_context() or _CONTINUE)
        self._entries += writer.entries
        entries += writer.entries

        await self._launch(entries, unfinished=self._position.role == "user")
        if prompt is not None:
            await self._send(prompt)
        return before, begin

    async def _deliver(self, turn: Turn) -> None:
        """Hand ``turn`` to the live process, which waits at its anchor."""

        self._context, blocks = _compose(m for m in turn.delta if m.role != "tool")
        if not self._open_calls:
            await self._send(blocks or _marked(self._take_context() or _CONTINUE))
            return
        if blocks:
            # Queued input joins the running turn with the results. It must be queued
            # before the last result, or it would start a turn of its own.
            known = len(self._entries)
            await self._send(blocks)
            queued = await self._recorded(
                lambda: any(
                    entry["type"] == "queue-operation" and entry.get("operation") == "enqueue"
                    for entry in self._entries[known:]
                )
            )
            if not queued:
                raise HarnessProviderError("Claude Code did not take the user's message in time")
        for message in turn.delta:
            if message.role == "tool":
                self._result(str(message.tool_call_id)).set_result(message)
        self._open_calls = []

    async def _send(self, blocks: list[dict[str, Any]]) -> None:
        await self._query(blocks, composed=True)

    async def _query(self, content: Any, *, composed: bool) -> None:
        async def messages() -> Any:
            # Composed text is never searched for slash commands or @file mentions.
            yield {
                "type": "user",
                "message": {"role": "user", "content": content},
                "parent_tool_use_id": None,
                "client_composed": composed,
            }

        await self._client.query(messages())

    def _take_context(self) -> str | None:
        context, self._context = self._context, None
        return context

    def _writer(self, position: TranscriptPosition) -> TranscriptWriter:
        return TranscriptWriter(position, self.native_session_id, CLAUDE_CODE_RELEASE.version)

    def _result(self, call_id: str) -> asyncio.Future[Any]:
        # A result can arrive before Claude Code starts the call: it runs calls that are
        # not read-only one after another.
        return self._results.setdefault(call_id, asyncio.get_running_loop().create_future())

    # Process

    async def _launch(self, entries: list[dict[str, Any]], *, unfinished: bool) -> None:
        directory, config = self._spec.directory, self._spec.config
        self._sdk = await asyncio.to_thread(load_sdk, self._spec.installation.root)
        config_dir = directory / "config"
        prompt_file = directory / "system-prompt"
        prompt_file.write_text(f"{config.system_prompt}\n\n{HOST_NOTE}", encoding="utf-8")
        if entries:
            path = config_dir / "projects" / PROJECT_KEY / f"{self.native_session_id}.jsonl"
            await in_thread(write_transcript, path, entries)
        argv = [
            str(self._spec.installation.binary),
            "--output-format=stream-json",
            "--input-format=stream-json",
            "--verbose",
            "--include-partial-messages",
            "--session-mirror",
            "--thinking-display=summarized",
            f"--system-prompt-file={prompt_file}",
            f"--model={config.model}",
            "--tools=",
            "--setting-sources=",
            "--strict-mcp-config",
            "--allowedTools=mcp__cognis",
            "--permission-mode=dontAsk",
            "--mcp-config",
            json.dumps({"mcpServers": {"cognis": {"type": "sdk", "name": "cognis"}}}),
            "--settings",
            json.dumps(_SETTINGS),
        ]
        if config.effort:
            argv.append(f"--effort={config.effort}")
        if config.output_schema is not None:
            argv.append(f"--json-schema={json.dumps(config.output_schema)}")
        if entries:
            argv += [f"--resume={self.native_session_id}", "--await-initialize"]
        else:
            argv.append(f"--session-id={self.native_session_id}")
        self._process = ClaudeProcess(
            argv, self._environment(unfinished=unfinished), WORKING_DIRECTORY, self._on_transcript
        )
        self._client = self._sdk.ClaudeSDKClient(self._options(), transport=self._process)
        try:
            async with asyncio.timeout(_START_SECONDS):
                await self._client.connect()
        except TimeoutError as exc:
            raise HarnessProviderError("Claude Code did not start in time") from exc
        except self._sdk.ClaudeSDKError as exc:
            raise HarnessProviderError(f"Claude Code did not start ({type(exc).__name__})") from exc
        self._pump = asyncio.create_task(self._receive(), name="claude-session")

    def _environment(self, *, unfinished: bool) -> dict[str, str]:
        """Build the process environment from nothing; only here is the credential."""

        spec, home = self._spec, str(self._spec.directory)
        env = network_environment("NODE_EXTRA_CA_CERTS") | _FIXED_ENV
        env |= {
            "HOME": home,
            "TMPDIR": home,
            "CLAUDE_CONFIG_DIR": str(spec.directory / "config"),
        }
        env[
            "ANTHROPIC_API_KEY" if spec.credential.kind == "api_key" else "CLAUDE_CODE_OAUTH_TOKEN"
        ] = spec.credential.api_key
        if spec.config.base_url:
            env["ANTHROPIC_BASE_URL"] = spec.config.base_url
        if window := spec.config.context_window:
            # Claude Code compacts at the window minus its output reserve and a buffer.
            env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(window)
            env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(max(window, _MIN_COMPACT_WINDOW))
            if window < _MIN_COMPACT_WINDOW:
                # A percentage of the smallest window moves the point down with the window.
                share = 100 * window / _MIN_COMPACT_WINDOW
                env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = f"{share:g}"
        if spec.config.max_output_tokens:
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(spec.config.max_output_tokens)
        if spec.config.prompt_cache_ttl:
            # Otherwise 1 hour on a subscription and 5 minutes with an API key.
            env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = spec.config.prompt_cache_ttl
        if unfinished:
            env["CLAUDE_CODE_RESUME_INTERRUPTED_TURN"] = "1"
            env["CLAUDE_CODE_RESUME_PROMPT"] = _marked(_CONTINUE)[0]["text"]
        return env

    def _options(self) -> Any:
        sdk = self._sdk

        def hooks(*callbacks: Any) -> list[Any]:
            return [sdk.HookMatcher(hooks=[callback]) for callback in callbacks]

        return sdk.ClaudeAgentOptions(
            # The text comes from the file on the command line. Without a snapshot a
            # resumed session takes the current prompt instead of its recorded one.
            system_prompt={"type": "custom", "prompt": "", "snapshot": False},
            hooks={
                "UserPromptSubmit": hooks(self._on_prompt),
                "PostToolUse": hooks(self._add_context),
                "PostToolUseFailure": hooks(self._add_context),
                "SessionStart": hooks(
                    *(self._after_compaction_hook(n) for n in range(_AFTER_COMPACTION_HOOKS))
                ),
                "PostCompact": hooks(self._on_compacted),
            },
            mcp_servers={"cognis": {"type": "sdk", "name": "cognis", "instance": self._server()}},
        )

    def _server(self) -> Any:
        """Offer the Cognis tools. A call returns when Cognis delivers its result."""

        from mcp.server import Server
        from mcp.types import CallToolResult, ImageContent, TextContent, Tool, ToolAnnotations

        server: Any = Server("cognis")
        tools = [
            Tool(
                name=tool.name,
                description=tool.description,
                inputSchema=tool.input_schema,
                annotations=ToolAnnotations(readOnlyHint=tool.read_only),
                # Cognis already limited the result; this is the harness maximum.
                _meta={"anthropic/maxResultSizeChars": MCP_RESULT_MAX_CHARS},
            )
            for tool in self._spec.config.tools
        ]

        async def list_tools() -> list[Tool]:
            return tools

        async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
            del name, arguments  # The controller has them from the stream.
            call_id = server.request_context.meta.model_dump()["claudecode/toolUseId"]
            message: HarnessMessage = await self._result(call_id)
            self._results.pop(call_id, None)
            return CallToolResult(
                content=[
                    TextContent(type="text", text=block["text"])
                    if block["type"] == "text"
                    else ImageContent(
                        type="image",
                        data=block["source"]["data"],
                        mimeType=block["source"]["media_type"],
                    )
                    for block in native_blocks(message.content)
                ],
                isError=message.is_error,
            )

        server.list_tools()(list_tools)
        server.call_tool(validate_input=False)(call_tool)
        return server

    async def _receive(self) -> None:
        try:
            async for message in self._client.receive_messages():
                self._messages.put_nowait(message)
        except Exception as exc:
            # Content-free: the message of an SDK error can quote protocol data.
            logger.warning("Claude Code session failed: %s", type(exc).__name__)
        finally:
            self._messages.put_nowait(None)
            if not self._ended:
                self._ended = True
                self._spec.on_exit()

    def _on_transcript(self, entries: list[dict[str, Any]]) -> None:
        self._entries += entries
        for entry in entries:
            self._position.advance(entry)
        self._entries_changed.set()

    # Hooks

    async def _on_prompt(self, data: Any, call_id: Any, context: Any) -> dict[str, Any]:
        if self._hold_turn:
            return {"decision": "block", "reason": "The conversation is compacted first."}
        return await self._add_context(data, call_id, context)

    async def _add_context(self, data: Any, call_id: Any, context: Any) -> dict[str, Any]:
        del call_id, context
        return _hook_context(data["hook_event_name"], self._take_context())

    def _after_compaction_hook(self, index: int) -> Any:
        async def hook(data: Any, call_id: Any, context: Any) -> dict[str, Any]:
            del call_id, context
            if data.get("source") != "compact" or index >= len(self._after_compaction):
                return {}
            return _hook_context(data["hook_event_name"], self._after_compaction[index])

        return hook

    async def _on_compacted(self, data: Any, call_id: Any, context: Any) -> dict[str, Any]:
        del call_id, context
        raw = str(data.get("compact_summary") or "")
        summary = re.search(r"<summary>(.*)</summary>", raw, re.DOTALL)
        self._summaries.append((summary.group(1) if summary else raw).strip())
        return {}

    # Answers

    async def _answer(
        self, turn: Turn, sink: ExchangeSink, before: TranscriptPosition, begin: int
    ) -> Outcome:
        """Stream one model response. What fails after it does not change it."""

        response: _Response | None = None
        failure = _Failure(self._spec.credential)
        while True:
            try:
                message = await self._next(failure, sink)
                if isinstance(message, self._sdk.ResultMessage):
                    # Before a failure: what was spent beside the answer is paid either way.
                    self._account(message, response.usage if response else {}, sink)
                    failure.raise_for(message)
            except HarnessProviderError:
                if response is None or not response.complete:
                    raise
                return await self._cut(turn, sink, response, before, begin)
            if isinstance(message, self._sdk.StreamEvent):
                event = message.event
                sink.observe(event)
                if event["type"] == "message_start":
                    started = event["message"]
                    response = _Response(started["id"], started["model"], dict(started["usage"]))
                elif response is not None:
                    self._stream(response, event, sink)
                    if event["type"] == "message_delta" and self._would_continue(response):
                        return await self._cut(turn, sink, response, before, begin)
                    if event["type"] == "message_stop":
                        response.complete = True
                        if response.calls:
                            break
            elif isinstance(message, self._sdk.ResultMessage):
                if response is None:
                    raise HarnessProviderError("Claude Code ended the turn without an answer")
                break
        written = await self._recorded(lambda: self._holds(response))
        self._open_calls = response.calls
        self._report(sink)
        if response.calls:
            # Claude Code reports its own totals only at the end of the turn.
            self._count(response.usage)
        return Outcome(
            response_id=response.id,
            finish_reason=map_stop_reason(response.stop_reason),
            usage=compat_usage(response.usage),
            transcript_complete=written,
            open_tool_calls=response.calls,
        )

    def _stream(self, response: _Response, event: dict[str, Any], sink: ExchangeSink) -> None:
        kind, index = event["type"], event.get("index", 0)
        if kind == "content_block_start":
            block = response.blocks[index] = dict(event["content_block"])
            if block.get("name") == _STRUCTURED_OUTPUT and self._structured:
                response.blocks[index] = {"type": "text", "text": ""}
                response.structured = index
            elif block["type"] == "tool_use":
                response.arguments[index] = ""
                sink.tool_call(
                    len(response.arguments) - 1,
                    call_id=block["id"],
                    name=block["name"],
                    arguments="",
                )
        elif kind == "content_block_delta":
            block, delta = response.blocks[index], event["delta"]
            if delta["type"] == "text_delta":
                block["text"] += delta["text"]
                if not self._structured:
                    sink.text(delta["text"])
            elif delta["type"] == "thinking_delta":
                block["thinking"] += delta["thinking"]
                sink.reasoning(delta["thinking"])
            elif delta["type"] == "signature_delta":
                block["signature"] = block.get("signature", "") + delta["signature"]
            elif index == response.structured:
                block["text"] += delta["partial_json"]
            elif delta["type"] == "input_json_delta":
                response.arguments[index] += delta["partial_json"]
                sink.tool_call(
                    list(response.arguments).index(index), arguments=delta["partial_json"]
                )
        elif kind == "message_delta":
            response.stop_reason = event["delta"].get("stop_reason")
            response.usage |= {k: v for k, v in event["usage"].items() if v is not None}
            for index, arguments in response.arguments.items():
                response.blocks[index]["input"] = _parse_arguments(arguments)
            if self._structured:
                self._finish_structured(response, sink)

    @property
    def _structured(self) -> bool:
        return self._spec.config.output_schema is not None

    def _finish_structured(self, response: _Response, sink: ExchangeSink) -> None:
        """Give the caller only the structured answer, or the plain text without one."""

        if response.structured is not None:
            response.blocks = {
                index: block
                for index, block in response.blocks.items()
                if block["type"] != "text" or index == response.structured
            }
            if response.stop_reason == "tool_use" and not response.calls:
                response.stop_reason = "end_turn"
        for block in response.content:
            if block["type"] == "text":
                sink.text(block["text"])

    def _would_continue(self, response: _Response) -> bool:
        """Whether Claude Code would send another request instead of handing over."""

        if self._structured:
            # It repeats the request until the answer matches; Cognis does that itself.
            return True
        known = {tool.name for tool in self._spec.config.tools}
        tools = [block for block in response.blocks.values() if block["type"] == "tool_use"]
        if any(tool["name"] not in known or tool["input"] is None for tool in tools):
            return True
        return response.stop_reason in {
            "max_tokens",
            "model_context_window_exceeded",
            "refusal",
        } or not any(block["type"] != "thinking" for block in response.content)

    async def _cut(
        self,
        turn: Turn,
        sink: ExchangeSink,
        response: _Response,
        before: TranscriptPosition,
        begin: int,
    ) -> Outcome:
        """End the process and record its turn here, before it sends another request."""

        if self._boundaries:
            # The compaction cannot be written here, so its entries must be there first.
            # They normally are, long before the end of the answer.
            await self._recorded(lambda: self._holds_compaction(begin), _COMPACTION_SECONDS)
        await self.close()
        complete = True
        if self._boundaries:
            # Parts of the response, and of what Claude Code began after it, may follow.
            complete = self._holds_compaction(begin)
            end = next(
                (n for n, entry in enumerate(self._entries) if _belongs_to(entry, response)),
                len(self._entries),
            )
            del self._entries[end:]
            position = before.copy()
            for entry in self._entries[begin:]:
                position.advance(entry)
            writer = self._writer(position)
        else:
            # How much of this turn was mirrored is a matter of luck, so it is replaced.
            del self._entries[begin:]
            writer = self._writer(before)
            writer.add_messages(turn.delta)
        blocks = response.content
        for block in blocks:
            if block["type"] == "tool_use" and block["input"] is None:
                block["input"] = {}
        writer.add_response(
            response.id,
            response.model,
            blocks or [{"type": "text", "text": ""}],
            response.stop_reason,
        )
        self._entries += writer.entries
        self._report(sink)
        return Outcome(
            response_id=response.id,
            finish_reason=map_stop_reason(response.stop_reason),
            usage=compat_usage(response.usage),
            transcript_complete=complete,
            open_tool_calls=response.calls,
        )

    # Compaction

    async def _compact(self, turn: Turn, sink: ExchangeSink, begin: int) -> Outcome:
        """Let Claude Code summarise the session."""

        if self._hold_turn:
            # The unfinished turn starts by itself and ends in the hook that holds it.
            held = _Failure(self._spec.credential)
            while not isinstance(await self._next(held, sink), self._sdk.ResultMessage):
                pass
            self._hold_turn = False
        await self._query("/compact", composed=False)
        failure = _Failure(self._spec.credential)
        while True:
            message = await self._next(failure, sink)
            if isinstance(message, self._sdk.ResultMessage):
                break
        self._account(message, {}, sink)
        if not self._summaries:
            failure.raise_for(message, always=True)
        written = await self._recorded(lambda: self._holds_compaction(begin))
        self._report(sink)
        sink.text(self._summaries[-1])
        return Outcome(
            response_id=turn.compaction_anchor(),
            finish_reason="stop",
            usage={},
            transcript_complete=written,
        )

    # Shared

    async def _next(self, failure: _Failure, sink: ExchangeSink) -> Any:
        """Return the next message, after noting what every exchange has to note."""

        sdk = self._sdk
        message = await self._messages.get()
        if message is None:
            raise HarnessProviderError(
                "Claude Code ended unexpectedly", category=MidStreamErrorCategory.CONNECTION
            )
        if isinstance(message, sdk.SystemMessage):
            if message.data.get("status") == "requesting":
                sink.request_sent()
            elif message.subtype == "compact_boundary":
                self._boundaries.append(message.data.get("compact_metadata") or {})
            elif message.data.get("compact_result") == "failed":
                failure.compaction_failed = True
        elif isinstance(message, sdk.AssistantMessage):
            failure.note(message)
        elif isinstance(message, sdk.RateLimitEvent):
            info = message.rate_limit_info
            failure.resets_at = info.resets_at
            sink.event(
                HarnessRateLimitEvent(
                    status=info.status,
                    window=info.rate_limit_type,
                    utilization=info.utilization,
                    resets_at=info.resets_at,
                )
            )
        return message

    async def _recorded(self, condition: Any, seconds: float = _TRANSCRIPT_SECONDS) -> bool:
        """Wait until the mirrored transcript satisfies ``condition``."""

        try:
            async with asyncio.timeout(seconds):
                while not condition():
                    self._entries_changed.clear()
                    await self._entries_changed.wait()
        except TimeoutError:
            logger.warning("Claude Code did not write its transcript in time")
            return False
        return True

    def _holds(self, response: _Response) -> bool:
        # Only entries of the response itself count: others mention its call IDs earlier.
        written = [
            block
            for entry in self._entries
            if _belongs_to(entry, response)
            for block in message_blocks(entry)
        ]
        calls = {block["id"] for block in written if block["type"] == "tool_use"}
        return len(written) >= len(response.content) and calls >= set(response.calls)

    def _holds_compaction(self, begin: int) -> bool:
        entries = self._entries[begin:]
        starts = [n for n, entry in enumerate(entries) if entry.get("isCompactSummary")]
        return bool(starts) and (
            not self._after_compaction
            or any(
                (entry.get("attachment") or {}).get("type") == "hook_additional_context"
                for entry in entries[starts[-1] :]
            )
        )

    def _report(self, sink: ExchangeSink) -> None:
        """Report the transcript, then the compactions in it."""

        if self._entries:
            sink.event(HarnessTranscriptEvent(entries=self._entries))
            self._entries = []
        for summary, boundary in zip(self._summaries, self._boundaries, strict=False):
            sink.event(
                HarnessCompactionEvent(
                    trigger="manual" if boundary.get("trigger") == "manual" else "auto",
                    summary=summary,
                    tokens_before=boundary.get("pre_tokens"),
                    tokens_after=boundary.get("post_tokens"),
                )
            )

    def _count(self, usage: dict[str, Any]) -> None:
        for key in _USAGE_KEYS:
            self._accounted[key] += usage.get(key) or 0

    def _account(self, result: Any, usage: dict[str, Any], sink: ExchangeSink) -> None:
        """Report what Claude Code's cumulative totals hold beyond what is known so far."""

        self._count(usage)
        extra = {}
        for key, name in _USAGE_KEYS.items():
            total = sum(model.get(name) or 0 for model in (result.model_usage or {}).values())
            if total > self._accounted[key]:
                extra[key] = total - self._accounted[key]
                self._accounted[key] = total
        if extra:
            sink.event(HarnessUsageEvent(usage=extra))


def _belongs_to(entry: dict[str, Any], response: _Response) -> bool:
    return entry["type"] == "assistant" and bool(entry["message"].get("id") == response.id)


class _Failure:
    """Collects what Claude Code says about a failed request."""

    def __init__(self, credential: HarnessCredential) -> None:
        self._credential = credential
        self.resets_at: int | None = None
        # Claude Code tried to compact on its own and gave up.
        self.compaction_failed = False
        self._kind: str | None = None
        self._text = ""

    def note(self, message: Any) -> None:
        """Remember an error message. Claude Code marks its own with a synthetic model."""

        if message.error or message.model == "<synthetic>":
            self._kind = message.error
            self._text = " ".join(getattr(block, "text", "") for block in message.content)

    def raise_for(self, result: Any, *, always: bool = False) -> None:
        """Raise when ``result``, which can say ``success`` anyway, ends a failed request."""

        if not (always or result.is_error or self._kind):
            return
        status = result.api_error_status
        if status is None and (found := re.search(r"API Error:\D{0,40}\b([45]\d\d)\b", self._text)):
            status = int(found.group(1))
        if self._text.startswith(("Prompt is too long", "Autocompact is thrashing")):
            category = MidStreamErrorCategory.CONTEXT_OVERFLOW
        elif status is not None and status >= 500:
            category = MidStreamErrorCategory.PROVIDER_5XX
        elif status in {401, 403}:
            category = MidStreamErrorCategory.AUTHENTICATION
        elif status == 429:
            category = MidStreamErrorCategory.RATE_LIMIT
        elif status is not None or always:
            category = MidStreamErrorCategory.INVALID_REQUEST
        else:
            category = _ERROR_CATEGORIES.get(self._kind or "", MidStreamErrorCategory.CONNECTION)
        raise HarnessProviderError(
            without_credentials(self._text, self._credential)
            or "Claude Code could not complete the request",
            category=category,
            retry_after_seconds=_seconds_until(self.resets_at)
            if category is MidStreamErrorCategory.RATE_LIMIT
            else None,
            native_compaction_failed=category is MidStreamErrorCategory.CONTEXT_OVERFLOW
            and self.compaction_failed,
        )


def _seconds_until(timestamp: int | None) -> float | None:
    return max(0.0, timestamp - time.time()) if timestamp is not None else None


def _compose(messages: Any) -> tuple[str | None, list[dict[str, Any]]]:
    """Return hook context and user blocks for user text and notices.

    Notices go through the hook up to its limit; what is longer becomes a marked block.
    """

    context: list[str] = []
    blocks: list[dict[str, Any]] = []
    for message in messages:
        if message.role != "notice":
            blocks += native_blocks(message.content)
            continue
        text = plain_text(message)
        if len("\n\n".join([*context, text])) <= _HOOK_CHARS:
            context.append(text)
        else:
            blocks += _marked(text)
    return "\n\n".join(context) or None, blocks


def _marked(text: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": f"<system-notice>\n{text}\n</system-notice>"}]


def _hook_context(event: str, text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _split_text(text: str) -> list[str]:
    """Split text for the compaction hooks, at line breaks where possible."""

    parts = []
    while len(text) > _HOOK_CHARS:
        end = text.rfind("\n", 1, _HOOK_CHARS) + 1 or _HOOK_CHARS
        parts.append(text[:end])
        text = text[end:]
    if text:
        parts.append(text)
    if len(parts) > _AFTER_COMPACTION_HOOKS:
        raise ValueError("The text for after a compaction is too long for the harness")
    return parts


def _parse_arguments(arguments: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(arguments or "{}")
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
