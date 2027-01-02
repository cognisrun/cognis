"""Tool-call argument pieces of executors that do not stream them exactly.

Compatibility path. Consumer: executors from before ``TOOL_ARGUMENT_STREAM_PROTOCOL``,
which do not announce it at executor.ready. Their Responses bridge passes on a call's
whole arguments again without ``REPLACE_ARGUMENTS``, and the controller joined their
pieces with the merge below. ``route_stream`` passes such a stream on unchanged and
marks its chunks with ``LEGACY_TOOL_ARGUMENT_MERGE``; the collectors that merged
before (``StreamAccumulator`` and ``collect_stream``) join marked chunks with this merge,
and everything else (the ``/v1`` relay) gets the pieces as they came. The merge guesses
replays from the text and can drop characters; it stays only for these executors.
Remove this module and the marker when no supported executor release lacks the protocol.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cognis import json_codec as json

# Top-level key of a route_stream chunk from an executor without the protocol.
LEGACY_TOOL_ARGUMENT_MERGE = "legacy_tool_argument_merge"


@dataclass(frozen=True)
class _Merge:
    merged: str
    emitted: str
    replaced: bool = False


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _is_structural_continuation(existing: str, incoming: str) -> bool:
    if _parse_json_object(incoming) is None and any(
        char not in "{}[],: \t\r\n" for char in incoming
    ):
        return False
    combined = (existing + incoming).strip()
    if not combined.startswith("{"):
        return False
    try:
        parsed = json.loads(combined)
    except json.JSONDecodeError as error:
        return error.pos == len(combined) and error.msg in {
            "Expecting value",
            "Expecting property name enclosed in double quotes",
            "Expecting ',' delimiter",
        }
    return isinstance(parsed, dict)


def _merge(existing: str, incoming: str) -> _Merge:
    """The controller's argument merge before the protocol, unchanged."""

    if not incoming:
        return _Merge(merged=existing, emitted="")
    if not existing:
        return _Merge(merged=incoming, emitted=incoming)
    if incoming.startswith(existing):
        return _Merge(merged=incoming, emitted=incoming[len(existing) :])
    if _is_structural_continuation(existing, incoming):
        return _Merge(merged=existing + incoming, emitted=incoming)
    if existing.startswith(incoming):
        return _Merge(merged=existing, emitted="")
    existing_object = _parse_json_object(existing)
    incoming_object = _parse_json_object(incoming)
    if incoming_object is not None and existing_object is None and len(incoming) >= len(existing):
        return _Merge(merged=incoming, emitted=incoming, replaced=True)
    if (
        incoming_object is not None
        and existing_object is not None
        and existing_object != incoming_object
    ):
        return _Merge(merged=incoming, emitted=incoming, replaced=True)
    for overlap in range(min(len(existing), len(incoming)), 0, -1):
        if existing.endswith(incoming[:overlap]):
            emitted = incoming[overlap:]
            return _Merge(merged=existing + emitted, emitted=emitted)
    return _Merge(merged=existing + incoming, emitted=incoming)


def merge_legacy_tool_arguments(existing: str, incoming: str) -> str:
    """Return a call's arguments after one piece, joined as the controller did before."""

    return _merge(existing, incoming).merged
