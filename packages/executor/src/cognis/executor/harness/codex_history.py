"""The conversation of a Codex thread as Responses items.

Codex keeps its threads in memory only. A session is reopened by injecting this history
into a new thread, so the transcript is the list of items and nothing else of Codex. Its
entries are:

``{"type": "item", "item": {...}}``              one Responses item, as Codex sends it
``{"type": "usage", "tokens": n, "window": n}``  context size after a response
``{"type": "compacted"}``                        the next items replace all earlier ones
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from cognis.executor.harness.messages import INTERRUPTED, plain_text
from cognis.providers.llm.harness_contracts import (
    HarnessBlock,
    HarnessMessage,
    HarnessTextBlock,
    HarnessTool,
)

# How Codex introduces the summary in the compacted conversation.
_SUMMARY_PREFIX = (
    "Another language model started to solve this problem and produced a summary of its "
    "thinking process. You also have access to the state of the tools that were used by that "
    "language model. Use this to build on the work that has already been done and avoid "
    "duplicating work. Here is the summary produced by the other language model, use the "
    "information in this summary to assist with your own analysis:"
)
# User text that Codex keeps verbatim when it compacts.
_KEPT_USER_TOKENS = 20_000
_BYTES_PER_TOKEN = 4
# An image costs tokens by its size in pixels, not by the length of its encoding.
_IMAGE_TOKENS = 2_000

_CALL_ID_CHARS = 64

# JSON schema keywords that Codex forwards, and those without a meaning for the model.
_FORWARDED_KEYWORDS = frozenset(
    {
        "type",
        "description",
        "enum",
        "const",
        "items",
        "minItems",
        "properties",
        "required",
        "additionalProperties",
        "anyOf",
        "oneOf",
        "allOf",
        "$ref",
        "$defs",
        "definitions",
    }
)
_SILENT_KEYWORDS = frozenset({"title", "$schema", "$id", "$comment"})
# Codex strips descriptions and nested objects of larger schemas.
_WHOLE_SCHEMA_BYTES = 5_000


class CodexHistory:
    """The items of one thread since its last compaction, and the entries to report."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.unreported: list[dict[str, Any]] = []
        self.open_calls: list[str] = []
        self.window: int | None = None
        self._tokens = 0
        self._bytes_since = 0
        # User text and notices that arrived before the results of open calls.
        self._waiting: list[dict[str, Any]] = []

    @classmethod
    def load(cls, path: Path) -> CodexHistory:
        """Read a transcript."""

        history = cls()
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    history._apply(json.loads(line))
        return history

    def copy(self) -> CodexHistory:
        """Return an independent history; the items themselves never change."""

        other = CodexHistory()
        for name, value in vars(self).items():
            setattr(other, name, [*value] if isinstance(value, list) else value)
        return other

    def report_everything(self) -> None:
        """Make the whole history unreported, for a session that starts with a copy."""

        self.unreported = [
            *({"type": "item", "item": item} for item in (*self.items, *self._waiting)),
            {"type": "usage", "tokens": self.tokens, "window": self.window},
        ]

    @property
    def tokens(self) -> int:
        """Estimate the size of the context: the last measured size and what came since."""

        return self._tokens + self._bytes_since // _BYTES_PER_TOKEN

    def append(self, *items: dict[str, Any]) -> None:
        """Add items at their place in the conversation."""

        for item in items:
            self._write({"type": "item", "item": item})

    def add_messages(self, messages: Iterable[HarnessMessage]) -> None:
        """Add Cognis messages that Codex did not see."""

        for message in messages:
            if message.role == "tool":
                self.append(self._result(message))
            elif message.role == "assistant":
                self.settle()
                self.append(*_assistant_items(message))
            else:
                self.append(*input_items([message]))

    def settle(self) -> None:
        """Give calls that never got a result the fact that they were interrupted."""

        for call_id in [*self.open_calls]:
            self.append(_output_item(call_id, INTERRUPTED))

    def measured(self, tokens: int, window: int | None) -> None:
        """Record the context size that Codex reported for the items so far."""

        self._write({"type": "usage", "tokens": tokens, "window": window})

    def compacted(self, summary: str) -> None:
        """Replace the items as Codex does: recent user text, then the summary."""

        kept = _kept_user_messages(self.items)
        self._write({"type": "compacted"})
        self.append(*kept, _message("user", [_text(f"{_SUMMARY_PREFIX}\n{summary}")]))

    def _result(self, message: HarnessMessage) -> dict[str, Any]:
        call_id = _call_id(message.tool_call_id or "")
        if call_id not in self.open_calls:
            # The API rejects a result without its call.
            raise ValueError("A tool result has no call in the harness transcript")
        blocks = input_blocks(message.content)
        plain = all(block["type"] == "input_text" for block in blocks) and len(blocks) < 2
        return _output_item(call_id, "".join(b["text"] for b in blocks) if plain else blocks)

    def _write(self, entry: dict[str, Any]) -> None:
        self.unreported.append(entry)
        self._apply(entry)

    def _apply(self, entry: dict[str, Any]) -> None:
        if entry["type"] == "compacted":
            self.items, self._waiting, self.open_calls = [], [], []
            self._tokens = self._bytes_since = 0
        elif entry["type"] == "usage":
            self._tokens, self._bytes_since = entry["tokens"], 0
            self.window = entry["window"] or self.window
        else:
            self._place(entry["item"])

    def _place(self, item: dict[str, Any]) -> None:
        self._bytes_since += _size(item)
        if self.open_calls and item.get("role") in {"user", "developer"}:
            # Results stay directly behind their calls.
            self._waiting.append(item)
            return
        self.items.append(item)
        if item["type"] == "function_call":
            self.open_calls.append(item["call_id"])
        elif item["type"] == "function_call_output":
            self.open_calls.remove(item["call_id"])
            if not self.open_calls:
                self.items += self._waiting
                self._waiting = []


def estimated_tokens(messages: Iterable[HarnessMessage]) -> int:
    """Estimate what messages add to the context."""

    items = [
        {
            "content": input_blocks(message.content),
            "calls": [c.arguments for c in message.tool_calls],
        }
        for message in messages
    ]
    return sum(map(_size, items)) // _BYTES_PER_TOKEN


def input_items(messages: Iterable[HarnessMessage]) -> list[dict[str, Any]]:
    """Convert user text and notices; Codex's own controller text has the developer role."""

    items = []
    for message in messages:
        if message.role == "notice":
            text = plain_text(message)
            blocks = [_text(text)] if text else []
        else:
            blocks = input_blocks(message.content)
        if blocks:
            items.append(_message("developer" if message.role == "notice" else "user", blocks))
    return items


def input_blocks(content: Iterable[HarnessBlock]) -> list[dict[str, Any]]:
    """Convert message content without empty text."""

    return [
        _text(block.text)
        if isinstance(block, HarnessTextBlock)
        else {
            "type": "input_image",
            "image_url": f"data:{block.media_type};base64,{block.data_base64}",
        }
        for block in content
        if not isinstance(block, HarnessTextBlock) or block.text
    ]


def tool_specification(tool: HarnessTool) -> dict[str, Any]:
    """Describe a tool as a dynamic tool without losing a part of its schema.

    Codex forwards only some JSON schema keywords and shortens large schemas. What it
    would drop goes into descriptions, which it passes on as they are: the keywords into
    the description of their own part, a large schema into that of the tool.
    """

    schema, description = _described(tool.input_schema), tool.description
    if len(_compact(schema).encode()) > _WHOLE_SCHEMA_BYTES:
        schema = tool.input_schema
        description = f"{description}\n\nJSON schema of the arguments:\n{_compact(schema)}".strip()
    return {
        "type": "function",
        "name": tool.name,
        "description": description,
        "inputSchema": schema,
    }


def _described(schema: Any) -> Any:
    """Copy a schema with the keywords Codex drops added to the description of their node."""

    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    dropped: dict[str, Any] = {}
    for key, value in schema.items():
        if key in {"properties", "$defs", "definitions"} and isinstance(value, dict):
            result[key] = {name: _described(part) for name, part in value.items()}
        elif key in {"anyOf", "oneOf", "allOf"} and isinstance(value, list):
            result[key] = [_described(part) for part in value]
        elif key in {"items", "additionalProperties"}:
            result[key] = _described(value)
        elif key in _FORWARDED_KEYWORDS:
            result[key] = value
        elif key not in _SILENT_KEYWORDS:
            dropped[key] = value
    if dropped:
        note = f"JSON schema: {_compact(dropped)}"
        result["description"] = f"{result.get('description') or ''}\n{note}".strip()
    return result


def _assistant_items(message: HarnessMessage) -> list[dict[str, Any]]:
    items = []
    if text := plain_text(message):
        items.append(_message("assistant", [{"type": "output_text", "text": text}]))
    items += [
        {
            "type": "function_call",
            "id": _item_id("fc"),
            "call_id": _call_id(call.id),
            "name": call.name,
            "arguments": _compact(call.arguments),
        }
        for call in message.tool_calls
    ]
    return items


def _output_item(call_id: str, output: str | list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "function_call_output",
        "id": _item_id("fco"),
        "call_id": call_id,
        "output": output,
    }


def _message(role: str, content: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "message", "id": _item_id("msg"), "role": role, "content": content}


def _text(value: str) -> dict[str, Any]:
    return {"type": "input_text", "text": value}


def _item_id(prefix: str) -> str:
    # Codex gives items without an ID one of this form, a new one in every thread.
    return f"{prefix}_{uuid.uuid4()}"


def _call_id(value: str) -> str:
    """Return a call ID the API accepts; its own IDs stay unchanged."""

    if len(value) <= _CALL_ID_CHARS:
        return value
    return f"call_{hashlib.sha256(value.encode()).hexdigest()[:32]}"


def _kept_user_messages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    remaining = _KEPT_USER_TOKENS
    for item in reversed(items):
        if item.get("role") != "user" or remaining <= 0:
            continue
        blocks = [part for part in item["content"] if part["type"] == "input_text"]
        text = "\n".join(part["text"] for part in blocks)
        if not text or text.startswith(f"{_SUMMARY_PREFIX}\n"):
            continue
        tokens = _tokens(text)
        if tokens > remaining:
            blocks = [_text(_shortened(text, remaining))]
        kept.insert(0, {**item, "content": blocks})
        remaining -= tokens
    return kept


def _shortened(text: str, tokens: int) -> str:
    """Cut the middle out of a text."""

    data = text.encode()
    half = tokens * _BYTES_PER_TOKEN // 2
    head, tail = data[:half].decode(errors="ignore"), data[-half:].decode(errors="ignore")
    return f"{head}…{_tokens(text) - tokens} tokens truncated…{tail}"


def _tokens(text: str) -> int:
    return -(-len(text.encode()) // _BYTES_PER_TOKEN)


def _size(item: dict[str, Any]) -> int:
    """Return the size of an item in bytes of text."""

    size = 0
    for value in item.values():
        for part in value if isinstance(value, list) else [value]:
            if isinstance(part, dict) and part.get("type") == "input_image":
                size += _IMAGE_TOKENS * _BYTES_PER_TOKEN
            else:
                size += len(_compact(part).encode())
    return size


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
