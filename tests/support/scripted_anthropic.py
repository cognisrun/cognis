"""Scripted Anthropic Messages endpoint on loopback. No real model is ever called.

Queue answers with :meth:`ScriptedAnthropic.reply` and :meth:`ScriptedAnthropic.fail`.
An answer with a ``key`` waits for a request that contains the key; of several known keys
the last one in the conversation counts, so parallel conversations each get their own.
When the queue is empty the newest user message decides, one directive per line:

``CALL <tool> {json}``  a tool call; several lines are parallel calls
``SAY <text>``          text

A message without directives is answered with ``ok``, tool results with ``done``, and a
Claude Code compaction request with :attr:`ScriptedAnthropic.summary`.

Two rules of the real API reject a request with 400 before any answer is planned:

- A thinking block this endpoint produced is bound to what preceded it: ``system``,
  ``tools`` and every earlier block, compared as parsed JSON without ``cache_control``
  and without thinking. A request that sends it back after any of these changed fails
  with "bound to a different conversation". Leaving out thinking is allowed, but the
  thinking a request sends must keep its order: each block after the first needs the
  thinking block that preceded it when it was produced.
- A ``system`` message inside ``messages`` that carries content may not come first,
  must directly follow a ``user`` message and must end ``messages`` or be followed by
  an ``assistant`` message. Consecutive system messages count as one.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Self

from aiohttp import web

_DIRECTIVE = re.compile(r"^(?:CALL \S+ \{.*\}|SAY .+)$", re.MULTILINE)
_COMPACTION_MARKER = "Do NOT call any tools"
OVERFLOW = "prompt is too long: 300000 tokens > 200000 maximum"
_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    429: "rate_limit_error",
    500: "api_error",
    529: "overloaded_error",
}


def text(value: str) -> dict[str, Any]:
    """Build a text block."""
    return {"type": "text", "text": value}


def thinking(value: str, signature: str = "sig") -> dict[str, Any]:
    """Build a thinking block."""
    return {"type": "thinking", "thinking": value, "signature": signature}


def call(name: str, arguments: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    """Build a tool call block."""
    return {
        "type": "tool_use",
        "id": call_id or f"toolu_{uuid.uuid4().hex[:20]}",
        "name": name,
        "input": arguments,
    }


@dataclass
class Request:
    """One recorded model request. The credential is reduced to its kind and tail."""

    path: str
    headers: dict[str, str]
    credential: str
    body: dict[str, Any]
    received: float = field(default_factory=time.monotonic)

    @property
    def messages(self) -> list[dict[str, Any]]:
        """Return the request messages with every content as a list of blocks."""
        return [
            {
                "role": message["role"],
                "content": [text(message["content"])]
                if isinstance(message["content"], str)
                else message["content"],
            }
            for message in self.body["messages"]
        ]

    @property
    def system(self) -> str:
        """Return the system prompt as one string."""
        system = self.body.get("system") or ""
        return system if isinstance(system, str) else "\n".join(b["text"] for b in system)

    def dump(self) -> str:
        """Return the messages as JSON text for containment checks."""
        return json.dumps(self.body["messages"], ensure_ascii=False)


@dataclass
class _Reply:
    blocks: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str | None = None
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    message: str = ""
    # Stream the first block, then wait here (or for the client to disconnect).
    hold: asyncio.Event | None = None
    input_tokens: int | None = None
    # Send the whole answer, then wait here with the connection open.
    linger: asyncio.Event | None = None
    # Seconds to wait before each delta.
    pause: float = 0.0


class ScriptedAnthropic:
    """An in-process endpoint; use it as an async context manager."""

    def __init__(self, port: int = 0) -> None:
        self.requests: list[Request] = []
        self.input_tokens = 1_000
        # Reported as read from the prompt cache, beside the input tokens.
        self.cache_read_tokens = 0
        self.output_tokens = 10
        self.summary = "SCRIPTED-SUMMARY of the work so far"
        # Compaction requests to reject as too long before one is answered.
        self.compaction_overflows = 0
        self.streaming = asyncio.Event()
        self.url = ""
        self._queue: deque[_Reply] = deque()
        self._keyed: dict[str, deque[_Reply]] = {}
        # Signature of each thinking block produced -> (its prefix, previous thinking).
        self._thinking: dict[str, tuple[str, str | None]] = {}
        self._signatures = itertools.count(1)
        self._port = port
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> Self:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_post("/v1/messages", self._messages)
        app.router.add_post("/v1/messages/count_tokens", self._count_tokens)
        app.router.add_route("*", "/{tail:.*}", self._other)
        # A client that goes away cancels its handler, so a held stream ends with it.
        self._runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self._port)
        await site.start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}"
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def reply(
        self,
        *blocks: dict[str, Any],
        stop_reason: str | None = None,
        hold: asyncio.Event | None = None,
        input_tokens: int | None = None,
        linger: asyncio.Event | None = None,
        key: str | None = None,
        pause: float = 0.0,
    ) -> None:
        """Queue one streamed answer."""
        self._waiting(key).append(
            _Reply(
                list(blocks),
                stop_reason,
                hold=hold,
                input_tokens=input_tokens,
                linger=linger,
                pause=pause,
            )
        )

    def fail(
        self,
        status: int,
        *,
        headers: dict[str, str] | None = None,
        message: str = "scripted failure",
        times: int = 1,
        key: str | None = None,
    ) -> None:
        """Queue one or more error responses."""
        for _ in range(times):
            self._waiting(key).append(_Reply(status=status, headers=headers or {}, message=message))

    def _waiting(self, key: str | None) -> deque[_Reply]:
        return self._queue if key is None else self._keyed.setdefault(key, deque())

    @property
    def last(self) -> Request:
        """Return the newest request."""
        return self.requests[-1]

    async def _messages(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.requests.append(_record(request, body))
        rejected = _misplaced_system(body["messages"]) or self._unbound_thinking(body)
        # Compaction is answered by content, so a queue only holds the answers of turns.
        if rejected:
            planned = _Reply(status=400, message=rejected)
        elif _is_compaction(body) and self.compaction_overflows:
            self.compaction_overflows -= 1
            planned = _Reply(status=400, message=OVERFLOW)
        elif _is_compaction(body):
            planned = _Reply([text(f"<analysis>a</analysis><summary>{self.summary}</summary>")])
        elif queue := pending(self._queue, self._keyed, body["messages"]):
            planned = queue.popleft()
        else:
            planned = _Reply(_plan(body))
        if planned.status != 200:
            error = {"type": _ERROR_TYPES[planned.status], "message": planned.message}
            return web.json_response(
                {"type": "error", "error": error}, status=planned.status, headers=planned.headers
            )
        planned.blocks = self._bind(body, planned.blocks)
        stop = planned.stop_reason or (
            "tool_use" if any(b["type"] == "tool_use" for b in planned.blocks) else "end_turn"
        )
        message = {
            "id": f"msg_{uuid.uuid4().hex[:24]}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": planned.input_tokens or self.input_tokens,
                "output_tokens": 1,
                "cache_read_input_tokens": self.cache_read_tokens,
                "cache_creation_input_tokens": 0,
            },
        }
        if not body.get("stream"):
            return web.json_response({**message, "content": planned.blocks, "stop_reason": stop})
        return await self._stream(request, message, planned, stop)

    async def _stream(
        self, request: web.Request, message: dict[str, Any], planned: _Reply, stop: str
    ) -> web.StreamResponse:
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)

        async def send(kind: str, **data: Any) -> None:
            payload = json.dumps({"type": kind, **data})
            await response.write(f"event: {kind}\ndata: {payload}\n\n".encode())

        await send("message_start", message=message)
        for index, block in enumerate(planned.blocks):
            start, deltas = _split(block)
            await send("content_block_start", index=index, content_block=start)
            for delta in deltas:
                await asyncio.sleep(planned.pause)
                await send("content_block_delta", index=index, delta=delta)
            await send("content_block_stop", index=index)
            if planned.hold is not None and index == 0:
                self.streaming.set()
                await planned.hold.wait()
        await send(
            "message_delta",
            delta={"stop_reason": stop, "stop_sequence": None},
            usage={"output_tokens": self.output_tokens},
        )
        await send("message_stop")
        if planned.linger is not None:
            self.streaming.set()
            await planned.linger.wait()
        return response

    def _bind(self, body: dict[str, Any], blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Give each thinking block of an answer its own signature and record its prefix."""
        flat = _flat(body["messages"])
        previous = next(
            (block["signature"] for _, block in reversed(flat) if _is_thinking(block)), None
        )
        bound = []
        for index, block in enumerate(blocks):
            if _is_thinking(block):
                signature = f"{block['signature']}.{next(self._signatures)}"
                before = flat + [("assistant", item) for item in blocks[:index]]
                self._thinking[signature] = (_prefix(body, before), previous)
                block, previous = {**block, "signature": signature}, signature
            bound.append(block)
        return bound

    def _unbound_thinking(self, body: dict[str, Any]) -> str | None:
        """Name the first thinking block whose prefix changed since it was produced."""
        flat: list[tuple[str, dict[str, Any]]] = []
        previous: str | None = None
        for position, message in enumerate(body["messages"]):
            for index, block in enumerate(_content(message)):
                known = (
                    self._thinking.get(block.get("signature", "")) if _is_thinking(block) else None
                )
                if known is not None:
                    prefix, produced_after = known
                    if prefix != _prefix(body, flat) or (
                        previous is not None and previous != produced_after
                    ):
                        return (
                            f"messages.{position}.content.{index}: "
                            "The block is bound to a different conversation"
                        )
                if _is_thinking(block):
                    previous = block.get("signature")
                flat.append((message["role"], block))
        return None

    async def _count_tokens(self, _: web.Request) -> web.Response:
        return web.json_response({"input_tokens": self.input_tokens})

    async def _other(self, _: web.Request) -> web.Response:
        return web.json_response({"data": []})


def pending(queue: deque[Any], keyed: dict[str, deque[Any]], conversation: Any) -> deque[Any]:
    """Return the queue that answers a conversation; it may be empty."""
    if keyed:
        shown = json.dumps(conversation, ensure_ascii=False)
        place, key = max((shown.rfind(key), key) for key in keyed)
        if place >= 0:
            return keyed[key]
    return queue


def _record(request: web.Request, body: dict[str, Any]) -> Request:
    headers = {key.lower(): value for key, value in request.headers.items()}
    bearer, api_key = headers.pop("authorization", None), headers.pop("x-api-key", None)
    credential = f"bearer:{bearer[-6:]}" if bearer else f"api_key:{(api_key or '')[-6:]}"
    return Request(request.path_qs, headers, credential, body)


def _split(block: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return the start block and deltas the real API would stream for ``block``.

    Text and tool input arrive in two pieces, split in the middle.
    """
    if block["type"] == "text":
        return {"type": "text", "text": ""}, [
            {"type": "text_delta", "text": p} for p in _halves(block["text"])
        ]
    if block["type"] == "thinking":
        return {"type": "thinking", "thinking": "", "signature": ""}, [
            {"type": "thinking_delta", "thinking": block["thinking"]},
            {"type": "signature_delta", "signature": block["signature"]},
        ]
    return {**block, "input": {}}, [
        {"type": "input_json_delta", "partial_json": p} for p in _halves(json.dumps(block["input"]))
    ]


def _halves(value: str) -> list[str]:
    middle = len(value) // 2
    return [p for p in (value[:middle], value[middle:]) if p]


def _content(message: dict[str, Any]) -> list[dict[str, Any]]:
    content = message.get("content")
    return [text(content)] if isinstance(content, str) else list(content or [])


def _is_thinking(block: dict[str, Any]) -> bool:
    return block.get("type") in {"thinking", "redacted_thinking"}


def _flat(messages: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    return [(message["role"], block) for message in messages for block in _content(message)]


def _without_cache_control(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_cache_control(v) for k, v in value.items() if k != "cache_control"}
    return [_without_cache_control(item) for item in value] if isinstance(value, list) else value


def _prefix(body: dict[str, Any], before: list[tuple[str, dict[str, Any]]]) -> str:
    """Digest of what a thinking block is bound to: system, tools and earlier blocks."""
    system = body.get("system") or []
    content = {
        "system": [text(system)] if isinstance(system, str) else system,
        "tools": body.get("tools") or [],
        "before": [[role, block] for role, block in before if not _is_thinking(block)],
    }
    shown = json.dumps(_without_cache_control(content), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(shown.encode()).hexdigest()


def _misplaced_system(messages: list[dict[str, Any]]) -> str | None:
    """Name a group of system messages with content in a place the API rejects."""
    position = 0
    while position < len(messages):
        if messages[position]["role"] != "system":
            position += 1
            continue
        end = position
        while end < len(messages) and messages[end]["role"] == "system":
            end += 1
        if any(_content(message) for message in messages[position:end]):
            after = messages[end]["role"] if end < len(messages) else None
            if position == 0:
                return "messages.0: a system message cannot be the first message"
            if messages[position - 1]["role"] != "user":
                return f"messages.{position}: a system message must directly follow a user turn"
            if after not in {None, "assistant"}:
                return (
                    f"messages.{position}: a system message must end messages or be "
                    "followed by an assistant turn"
                )
        position = end
    return None


def _block_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if b.get("type") == "text")


def _newest(body: dict[str, Any]) -> dict[str, Any]:
    # Harness notices can follow as ``system`` messages; the last real message decides.
    return next(m for m in reversed(body["messages"]) if m["role"] != "system")


def _is_compaction(body: dict[str, Any]) -> bool:
    return _COMPACTION_MARKER in _block_text(_newest(body)["content"])


CLEARED_TOOL_RESULT = "[Old tool result content cleared]"


def is_compaction(request: Request) -> bool:
    """Return true for a Claude Code compaction request."""
    return _is_compaction(request.body)


def history_rewrites(requests: list[Request]) -> list[str]:
    """Name each request that rewrote what the model saw before the first compaction.

    Up to the first compaction a request must repeat the previous one (system, tools and
    messages, without cache markers) and add to it, so the prompt cache holds. No request
    may clear a tool result, or ask the API to clear tool uses.
    """

    problems = []
    previous: Request | None = None
    compacted = False
    for index, request in enumerate(requests):
        if CLEARED_TOOL_RESULT in request.dump():
            problems.append(f"request {index} has a cleared tool result")
        edits = (request.body.get("context_management") or {}).get("edits") or []
        if cleared := [e["type"] for e in edits if e.get("type", "").startswith("clear_tool_uses")]:
            problems.append(f"request {index} asks the API for {cleared}")
        compacted = compacted or is_compaction(request)
        if compacted:
            continue
        if previous is not None:
            before = _without_cache_control(
                [previous.body.get("system"), previous.body.get("tools"), previous.messages]
            )
            after = _without_cache_control(
                [request.body.get("system"), request.body.get("tools"), request.messages]
            )
            if before[:2] != after[:2] or after[2][: len(before[2])] != before[2]:
                problems.append(f"request {index} does not extend request {index - 1}")
        previous = request
    return problems


def _plan(body: dict[str, Any]) -> list[dict[str, Any]]:
    content = _newest(body)["content"]
    results = (
        [b for b in content if b.get("type") == "tool_result"] if isinstance(content, list) else []
    )
    source = "\n".join([_block_text(content), *(_block_text(r.get("content")) for r in results)])
    blocks = []
    for line in _DIRECTIVE.findall(source):
        if line.startswith("SAY "):
            blocks.append(text(line[4:]))
        else:
            _, name, arguments = line.split(" ", 2)
            blocks.append(call(name, json.loads(arguments)))
    return blocks or [text("done" if results else "ok")]
