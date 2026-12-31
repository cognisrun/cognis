"""Scripted OpenAI Responses endpoint on loopback. No real model is ever called.

Queue answers with :meth:`ScriptedResponses.reply` and :meth:`ScriptedResponses.fail`.
When the queue is empty the newest user message or tool result decides, one directive per
line:

``CALL <tool> {json}``  a tool call; several lines are parallel calls
``SAY <text>``          text

A message without directives is answered with ``ok``, tool results with ``done``, and a
Codex compaction request with :attr:`ScriptedResponses.summary`.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Self

from aiohttp import web

from tests.support.scripted_anthropic import pending

_DIRECTIVE = re.compile(r"^(?:CALL \S+ \{.*\}|SAY .+)$", re.MULTILINE)
_COMPACTION_MARKER = "CONTEXT CHECKPOINT COMPACTION"


def text(value: str) -> dict[str, Any]:
    """Build an answer message."""
    return {
        "type": "message",
        "id": f"msg_{uuid.uuid4().hex[:20]}",
        "role": "assistant",
        "content": [{"type": "output_text", "text": value, "annotations": []}],
    }


def reasoning(value: str, encrypted: str = "encrypted") -> dict[str, Any]:
    """Build a reasoning item with a readable summary."""
    return {
        "type": "reasoning",
        "id": f"rs_{uuid.uuid4().hex[:20]}",
        "summary": [{"type": "summary_text", "text": value}],
        "encrypted_content": encrypted,
    }


def call(name: str, arguments: dict[str, Any] | str, call_id: str | None = None) -> dict[str, Any]:
    """Build a function call. A string is sent as it is."""
    return {
        "type": "function_call",
        "id": f"fc_{uuid.uuid4().hex[:20]}",
        "call_id": call_id or f"call_{uuid.uuid4().hex[:20]}",
        "name": name,
        "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
    }


@dataclass
class Request:
    """One recorded model request. The credential is reduced to its tail."""

    path: str
    headers: dict[str, str]
    credential: str
    body: dict[str, Any]
    received: float = field(default_factory=time.monotonic)

    @property
    def input(self) -> list[dict[str, Any]]:
        """Return the input items."""
        return list(self.body["input"])

    def dump(self) -> str:
        """Return the input as JSON text for containment checks."""
        return json.dumps(self.body["input"], ensure_ascii=False)


@dataclass
class _Reply:
    items: list[dict[str, Any]] = field(default_factory=list)
    incomplete: str | None = None
    # What the model says about its turn; ``False`` asks for another request.
    end_turn: bool | None = None
    # A ``response.failed`` event instead of an HTTP status.
    failed: dict[str, Any] | None = None
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    error: dict[str, Any] = field(default_factory=dict)
    # Stream the first item, if there is one, then wait here (or for the client to disconnect).
    hold: asyncio.Event | None = None
    input_tokens: int | None = None


class ScriptedResponses:
    """An in-process endpoint; use it as an async context manager."""

    def __init__(self, port: int = 0) -> None:
        self.requests: list[Request] = []
        # Everything that is not a model request, as "METHOD path".
        self.others: list[str] = []
        self.input_tokens = 1_000
        self.cached_tokens = 0
        self.output_tokens = 10
        self.summary = "SCRIPTED-SUMMARY of the work so far"
        self.streaming = asyncio.Event()
        self.url = ""
        self._queue: deque[_Reply] = deque()
        self._keyed: dict[str, deque[_Reply]] = {}
        self._port = port
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> Self:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_post("/v1/responses", self._responses)
        app.router.add_route("*", "/{tail:.*}", self._other)
        # A client that goes away cancels its handler, so a held stream ends with it.
        self._runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", self._port).start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}/v1"
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    def reply(
        self,
        *items: dict[str, Any],
        incomplete: str | None = None,
        end_turn: bool | None = None,
        failed: dict[str, Any] | None = None,
        hold: asyncio.Event | None = None,
        input_tokens: int | None = None,
        key: str | None = None,
    ) -> None:
        """Queue one streamed answer; see ``scripted_anthropic`` for ``key``."""
        self._waiting(key).append(
            _Reply(list(items), incomplete, end_turn, failed, hold=hold, input_tokens=input_tokens)
        )

    def fail(
        self,
        status: int,
        *,
        headers: dict[str, str] | None = None,
        times: int = 1,
        key: str | None = None,
        **error: Any,
    ) -> None:
        """Queue one or more error responses; ``error`` becomes the error object."""
        for _ in range(times):
            self._waiting(key).append(
                _Reply(
                    status=status,
                    headers=headers or {},
                    error={"message": "scripted failure", **error},
                )
            )

    def _waiting(self, key: str | None) -> deque[_Reply]:
        return self._queue if key is None else self._keyed.setdefault(key, deque())

    @property
    def last(self) -> Request:
        """Return the newest request."""
        return self.requests[-1]

    async def _responses(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        headers = {key.lower(): value for key, value in request.headers.items()}
        credential = headers.pop("authorization", "")[-6:]
        self.requests.append(Request(request.path_qs, headers, credential, body))
        # Compaction is answered by content, so a queue only holds the answers of turns.
        if _COMPACTION_MARKER in _item_text(body["input"][-1]):
            planned = _Reply([text(self.summary)])
        elif queue := pending(self._queue, self._keyed, body["input"]):
            planned = queue.popleft()
        else:
            planned = _Reply(_plan(body["input"]))
        if planned.status != 200:
            return web.json_response(
                {"error": planned.error}, status=planned.status, headers=planned.headers
            )
        return await self._stream(request, planned)

    async def _stream(self, request: web.Request, planned: _Reply) -> web.StreamResponse:
        response = web.StreamResponse(
            headers={"content-type": "text/event-stream", **planned.headers}
        )
        await response.prepare(request)

        async def send(kind: str, **data: Any) -> None:
            payload = json.dumps({"type": kind, **data})
            await response.write(f"event: {kind}\ndata: {payload}\n\n".encode())

        response_id = f"resp_{uuid.uuid4().hex[:24]}"
        await send("response.created", response={"id": response_id})
        if planned.hold is not None and not planned.items:
            await planned.hold.wait()
        for index, item in enumerate(planned.items):
            position = {"output_index": index, "item_id": item["id"]}
            await send("response.output_item.added", output_index=index, item=_empty(item))
            if item["type"] == "message":
                for part in _halves(item["content"][0]["text"]):
                    await send(
                        "response.output_text.delta", content_index=0, delta=part, **position
                    )
            elif item["type"] == "reasoning":
                for number, part in enumerate(item["summary"]):
                    await send(
                        "response.reasoning_summary_part.added", summary_index=number, **position
                    )
                    await send(
                        "response.reasoning_summary_text.delta",
                        summary_index=number,
                        delta=part["text"],
                        **position,
                    )
            elif item["type"] == "function_call":
                await send(
                    "response.function_call_arguments.delta", delta=item["arguments"], **position
                )
            if planned.hold is not None and index == 0:
                self.streaming.set()
                await planned.hold.wait()
            await send("response.output_item.done", output_index=index, item=item)
        final: dict[str, Any] = {
            "id": response_id,
            "output": planned.items,
            "usage": {
                "input_tokens": planned.input_tokens or self.input_tokens,
                "input_tokens_details": {"cached_tokens": self.cached_tokens},
                "output_tokens": self.output_tokens,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": (planned.input_tokens or self.input_tokens) + self.output_tokens,
            },
        }
        if planned.end_turn is not None:
            final["end_turn"] = planned.end_turn
        if planned.failed is not None:
            await send("response.failed", response={"id": response_id, "error": planned.failed})
        elif planned.incomplete is not None:
            final["incomplete_details"] = {"reason": planned.incomplete}
            await send("response.incomplete", response=final)
        else:
            await send("response.completed", response=final)
        return response

    async def _other(self, request: web.Request) -> web.Response:
        self.others.append(f"{request.method} {request.path}")
        return web.json_response({"error": {"message": "not scripted"}}, status=404)


def _halves(value: str) -> list[str]:
    middle = len(value) // 2
    return [part for part in (value[:middle], value[middle:]) if part]


def _empty(item: dict[str, Any]) -> dict[str, Any]:
    """Return the item as the real API announces it, before its content."""
    if item["type"] == "message":
        return {**item, "content": []}
    if item["type"] == "reasoning":
        return {**item, "summary": [], "encrypted_content": None}
    return {**item, "arguments": ""}


def _item_text(item: dict[str, Any]) -> str:
    content = item.get("content") if item["type"] == "message" else item.get("output")
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content or [])


def _plan(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Notices are developer messages; what follows the last answer decides.
    newest = []
    for item in reversed(items):
        if item.get("role") == "assistant" or item["type"] in {"function_call", "reasoning"}:
            break
        if item.get("role") != "developer":
            newest.insert(0, item)
    planned = []
    for line in _DIRECTIVE.findall("\n".join(map(_item_text, newest))):
        if line.startswith("SAY "):
            planned.append(text(line[4:]))
        else:
            _, name, arguments = line.split(" ", 2)
            planned.append(call(name, arguments))
    results = any(item["type"] == "function_call_output" for item in newest)
    return planned or [text("done" if results else "ok")]
