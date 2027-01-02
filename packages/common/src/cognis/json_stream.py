"""Helpers for assembling streamed JSON tool-call arguments.

Streamed tool-call deltas carry pieces of a call's arguments, and consumers
append them exactly. A provider adapter that receives the whole arguments again
(a Responses ``output_item.done``, for example) applies them with
``merge_json_snapshot`` and, when they replace what it passed on, marks its
delta with ``REPLACE_ARGUMENTS``. Nothing guesses replays from the text.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cognis import json_codec as json

# Key of a streamed tool-call delta whose arguments replace the call's text so far.
REPLACE_ARGUMENTS = "replace_arguments"
# Announced at executor.ready by executors whose streams follow this contract. The
# controller joins streams of executors without it as before (legacy_tool_arguments).
TOOL_ARGUMENT_STREAM_PROTOCOL = "tool-arguments-exact-v1"


@dataclass(frozen=True)
class IncrementalJsonMergeResult:
    """Describes how a snapshot of streamed JSON merged into the accumulator."""

    merged: str
    emitted: str
    replaced: bool = False


def recover_trailing_json_object(raw: str) -> dict[str, Any] | None:
    """Recover the last valid top-level JSON object that consumes the suffix.

    This handles provider/tool-call corruption where an invalid partial object is
    followed by a fully corrected JSON object for the same logical tool call.
    """

    raw = raw.strip()
    if not raw:
        return None
    decoder = json.JSONDecoder()
    recovered: dict[str, Any] | None = None
    for pos, char in enumerate(raw):
        if char != "{":
            continue
        try:
            parsed, end = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        if raw[end:].strip():
            continue
        recovered = parsed
    return recovered


def join_tool_call_arguments(existing: str, tool_delta: Mapping[str, Any]) -> str:
    """Return a call's arguments after one streamed tool-call delta."""

    function = tool_delta.get("function")
    arguments = function.get("arguments") if isinstance(function, Mapping) else None
    if not isinstance(arguments, str) or not arguments:
        return existing
    if tool_delta.get(REPLACE_ARGUMENTS):
        return arguments
    return existing + arguments


def merge_json_snapshot(existing: str, snapshot: str) -> IncrementalJsonMergeResult:
    """Apply a provider event that carries a call's whole arguments so far.

    The snapshot is authoritative: equal text changes nothing, a snapshot that
    extends the text adds its suffix, and any other snapshot replaces the text.
    """

    if not snapshot or snapshot == existing:
        return IncrementalJsonMergeResult(merged=existing, emitted="")
    if snapshot.startswith(existing):
        return IncrementalJsonMergeResult(merged=snapshot, emitted=snapshot[len(existing) :])
    return IncrementalJsonMergeResult(merged=snapshot, emitted=snapshot, replaced=True)
