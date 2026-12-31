"""The controller's side of harness exchanges, reduced to what executor tests need."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from cognis.executor.harness.host import HarnessHost
from cognis.executor.inference_types import CognisInferenceRequest
from cognis.providers.llm.harness_contracts import (
    HARNESS_EVENT_KEY,
    HARNESS_REQUEST_KEY,
    HARNESS_RESULT_KEY,
    HarnessConfig,
    HarnessKind,
    HarnessTool,
)


def user(text: str) -> dict[str, Any]:
    """Build a user message."""
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def notice(text: str) -> dict[str, Any]:
    """Build a controller notice."""
    return {"role": "notice", "content": [{"type": "text", "text": text}]}


def result(call_id: str, text: str = "", *, is_error: bool = False, **block: Any) -> dict[str, Any]:
    """Build a tool result."""
    content = [block or {"type": "text", "text": text}]
    return {"role": "tool", "tool_call_id": call_id, "content": content, "is_error": is_error}


def assistant(text: str, *calls: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
    """Build a message another provider wrote."""
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": text}] if text else [],
        "tool_calls": [{"id": i, "name": n, "arguments": a} for i, n, a in calls],
    }


TOOLS = [
    HarnessTool(
        name=name,
        description=name,
        input_schema={"type": "object", "properties": {}},
        read_only=name == "Read",
    )
    for name in ("Bash", "Read")
]


@dataclass
class Exchange:
    """One finished exchange as the controller sees it."""

    chunks: list[dict[str, Any]]

    @property
    def done(self) -> dict[str, Any]:
        """Return the terminal chunk."""
        return self.chunks[-1]

    @property
    def text(self) -> str:
        """Return the streamed answer text."""
        return "".join(c.get("content") or "" for c in self.chunks)

    @property
    def reasoning(self) -> str:
        """Return the streamed thinking."""
        return "".join(c.get("reasoning_content") or "" for c in self.chunks)

    @property
    def result(self) -> dict[str, Any] | None:
        """Return the exchange result, which only a success has."""
        return (self.done.get("backend_metadata") or {}).get(HARNESS_RESULT_KEY)

    @property
    def error(self) -> dict[str, Any]:
        """Return the normalized error."""
        return self.done.get("response_error") or {}

    @property
    def calls(self) -> list[tuple[str, str, Any]]:
        """Return the streamed tool calls as (id, name, arguments)."""
        calls: dict[int, dict[str, Any]] = {}
        for chunk in self.chunks:
            for part in chunk.get("tool_calls") or []:
                call = calls.setdefault(part["index"], {"arguments": ""})
                call["arguments"] += part["function"]["arguments"]
                if "id" in part:
                    call |= {"id": part["id"], "name": part["function"]["name"]}
        return [
            (c["id"], c["name"], json.loads(c["arguments"] or "{}"))
            for _, c in sorted(calls.items())
        ]

    def events(self, kind: str) -> list[dict[str, Any]]:
        """Return the harness events of one type."""
        events = [c[HARNESS_EVENT_KEY] for c in self.chunks if HARNESS_EVENT_KEY in c]
        return [event for event in events if event["type"] == kind]


@dataclass
class Session:
    """One Cognis session: keeps the committed transcript and anchor."""

    host: HarnessHost
    config: HarnessConfig
    api_key: str = "synthetic-key-000001"
    kind: str = "api_key"
    harness: HarnessKind = HarnessKind.CLAUDE_CODE
    # Of the credential; by default of the key itself.
    fingerprint: str | None = None
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    epoch: int = 1
    anchor: str | None = None
    native_session_id: str | None = None
    native_version: str = "2.1.0"
    entries: list[dict[str, Any]] = field(default_factory=list)

    def request(self, *delta: dict[str, Any], **changes: Any) -> CognisInferenceRequest:
        """Build an exchange request."""
        payload = {
            "harness": self.harness,
            "harness_session_id": self.session_id,
            "epoch": self.epoch,
            "config": self.config.model_dump(),
            "credential": {"kind": self.kind, "api_key": self.api_key},
            "credential_fingerprint": self.fingerprint
            or hashlib.sha256(self.api_key.encode()).hexdigest(),
            "anchor": self.anchor,
            "delta": list(delta),
            **changes,
        }
        return CognisInferenceRequest(
            request_id=uuid.uuid4().hex,
            model=self.config.model,
            messages=[],
            request_kwargs={HARNESS_REQUEST_KEY: payload},
            backend="harness",
        )

    async def send(self, *delta: dict[str, Any], **changes: Any) -> Exchange:
        """Run one exchange and commit a successful one."""
        chunks = [c async for c in self.host.stream_complete(self.request(*delta, **changes))]
        exchange = Exchange(chunks)
        if exchange.result is not None:
            assert exchange.result["transcript_complete"]
            self.anchor = exchange.result["anchor"]
            self.native_session_id = exchange.result["native_session_id"]
            self.native_version = exchange.result["native_version"]
            for event in exchange.events("transcript"):
                self.entries += event["entries"]
        return exchange

    async def upload(
        self, host: HarnessHost | None = None, *, fork: bool = False
    ) -> dict[str, Any]:
        """Upload the committed transcript in several parts; returns the source."""
        data = "".join(json.dumps(entry) + "\n" for entry in self.entries).encode()
        transfer_id = uuid.uuid4().hex
        size = max(1, len(data) // 3)
        parts = [data[n : n + size] for n in range(0, len(data), size)] or [b""]
        for index, part in enumerate(parts):
            await (host or self.host).transcript_part(
                transcript_part(transfer_id, index, part, last=index == len(parts) - 1)
            )
        return {
            "transfer_id": transfer_id,
            "native_session_id": self.native_session_id or "none",
            "native_version": self.native_version,
            "fork": fork,
        }


def transcript_part(
    transfer_id: str, index: int, data: bytes, *, last: bool = False
) -> dict[str, Any]:
    """Build one ``harness.transcript_part`` request."""
    return {
        "transfer_id": transfer_id,
        "index": index,
        "data_base64": base64.b64encode(data).decode(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "last": last,
    }
