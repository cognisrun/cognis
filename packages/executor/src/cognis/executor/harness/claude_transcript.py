"""Native Claude Code transcript entries for messages Claude Code did not write itself."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cognis.executor.harness.messages import INTERRUPTED, plain_text
from cognis.providers.llm.harness_contracts import HarnessBlock, HarnessMessage, HarnessTextBlock

# Fixed, because Claude Code derives the transcript directory from it.
WORKING_DIRECTORY = "/"
PROJECT_KEY = "-"


def read_transcript(path: Path) -> list[dict[str, Any]]:
    """Read all entries. They are never trimmed: Claude Code finds its own start."""

    with path.open(encoding="utf-8") as lines:
        return [json.loads(line) for line in lines if line.strip()]


def write_transcript(path: Path, entries: Iterable[dict[str, Any]]) -> None:
    """Write entries where Claude Code looks for a session."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as output:
        output.writelines(json.dumps(entry) + "\n" for entry in entries)


def native_blocks(content: Iterable[HarnessBlock]) -> list[dict[str, Any]]:
    """Convert message content; the API rejects empty text blocks."""

    return [
        {"type": "text", "text": block.text}
        if isinstance(block, HarnessTextBlock)
        else {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": block.media_type,
                "data": block.data_base64,
            },
        }
        for block in content
        if not isinstance(block, HarnessTextBlock) or block.text
    ]


def message_blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the content blocks of a user or assistant entry."""

    content = (entry.get("message") or {}).get("content")
    return content if isinstance(content, list) else []


class TranscriptPosition:
    """The end of a transcript: where the next entry attaches, and its open calls."""

    def __init__(self, entries: Iterable[dict[str, Any]] = ()) -> None:
        self.parent: str | None = None
        self.open_calls: list[str] = []
        # Role of the last message, which decides whether a turn is unfinished.
        self.role: str | None = None
        self._message_id: str | None = None
        for entry in entries:
            self.advance(entry)

    def advance(self, entry: dict[str, Any]) -> None:
        """Move behind ``entry``."""

        if entry.get("isSidechain") or not entry.get("uuid"):
            return
        self.parent = entry["uuid"]
        if entry["type"] == "assistant":
            self.role = "assistant"
            if entry["message"].get("id") != self._message_id:
                self._message_id = entry["message"].get("id")
                self.open_calls = []
            self.open_calls += [
                block["id"] for block in message_blocks(entry) if block["type"] == "tool_use"
            ]
        elif entry["type"] == "user":
            self.role = "user"
            settled = {block.get("tool_use_id") for block in message_blocks(entry)}
            self.open_calls = [call for call in self.open_calls if call not in settled]

    def copy(self) -> TranscriptPosition:
        """Return an independent position."""

        position = TranscriptPosition()
        position.parent, position.role = self.parent, self.role
        position.open_calls, position._message_id = [*self.open_calls], self._message_id
        return position


class TranscriptWriter:
    """Appends messages to a transcript as native entries."""

    def __init__(self, position: TranscriptPosition, session_id: str, version: str) -> None:
        self.entries: list[dict[str, Any]] = []
        self.position = position
        self._session_id = session_id
        self._version = version
        self._waiting: list[HarnessMessage] = []

    def add_messages(self, messages: Iterable[HarnessMessage]) -> None:
        """Append Cognis messages. Results stay directly behind their calls."""

        for message in messages:
            if message.role == "tool":
                self.add_result(message)
            elif message.role == "assistant":
                self.settle()
                blocks = native_blocks(message.content)
                blocks += [
                    {
                        "type": "tool_use",
                        "id": _call_id(call.id),
                        "name": call.name,
                        "input": call.arguments,
                    }
                    for call in message.tool_calls
                ]
                if blocks:
                    self.add_response(f"msg_{uuid.uuid4().hex[:24]}", "external", blocks)
            elif self.position.open_calls:
                self._waiting.append(message)
            else:
                self._add_input(message)
        self.settle()

    def add_result(self, message: HarnessMessage) -> None:
        """Append one tool result, and what waited for the last one."""

        call_id = _call_id(message.tool_call_id or "")
        if call_id not in self.position.open_calls:
            # The API rejects a result without its call.
            raise ValueError("A tool result has no call in the harness transcript")
        self.add_input(
            [
                {
                    "type": "tool_result",
                    "tool_use_id": call_id,
                    "content": native_blocks(message.content),
                    # As Claude Code writes it, so that the prompt cache still matches.
                    **({"is_error": True} if message.is_error else {}),
                }
            ]
        )
        self._release()

    def settle(self) -> None:
        """Give calls that never got a result the fact that they were interrupted."""

        for call_id in [*self.position.open_calls]:
            self.add_input(
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": [{"type": "text", "text": INTERRUPTED}],
                        "is_error": True,
                    }
                ]
            )
        self._release()

    def add_response(
        self, message_id: str, model: str, blocks: list[dict[str, Any]], stop: str | None = None
    ) -> None:
        """Append an assistant message."""

        self._append(
            "assistant",
            message={
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": blocks,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

    def add_notice(self, text: str) -> None:
        """Append controller text the way Claude Code records its own hook context."""

        self._append(
            "attachment",
            attachment={
                "type": "hook_additional_context",
                "content": [text],
                "hookName": "UserPromptSubmit",
                "hookEvent": "UserPromptSubmit",
                "toolUseID": f"hook-{uuid.uuid4()}",
            },
        )

    def _release(self) -> None:
        if not self.position.open_calls:
            waiting, self._waiting = self._waiting, []
            for message in waiting:
                self._add_input(message)

    def _add_input(self, message: HarnessMessage) -> None:
        if message.role == "notice":
            self.add_notice(plain_text(message))
        elif blocks := native_blocks(message.content):
            self.add_input(blocks)

    def add_input(self, blocks: list[dict[str, Any]]) -> None:
        """Append a user entry."""

        self._append("user", message={"role": "user", "content": blocks})

    def _append(self, kind: str, **body: Any) -> None:
        now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        entry = {
            "parentUuid": self.position.parent,
            "isSidechain": False,
            "type": kind,
            "uuid": str(uuid.uuid4()),
            "timestamp": now,
            "userType": "external",
            "cwd": WORKING_DIRECTORY,
            "sessionId": self._session_id,
            "version": self._version,
            **body,
        }
        self.entries.append(entry)
        self.position.advance(entry)


def _call_id(value: str) -> str:
    """Return a call ID the Anthropic API accepts; its own IDs stay unchanged."""

    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)
