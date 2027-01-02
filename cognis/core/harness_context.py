"""Context rules for models whose harness owns the context.

A harness (``ModelInfo.context_owner == "harness"``) keeps its own transcript and
compacts it. Cognis sends the full transcript with the response IDs that anchor
the harness session, and only mirrors a native compaction into Intaris. See
``docs/specs/17-harness-providers.md``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Literal

from cognis.core.current_policy_context import latest_current_policy
from cognis.core.message_markers import HARNESS_RESPONSE_ID, PREFIX_SUMMARY_START
from cognis.core.skill_context import latest_loaded_skills
from cognis.providers.llm.cache_policy import primary_conversation
from cognis.providers.llm.per_message_effort import REASONING_EFFORT_SETTING

logger = logging.getLogger(__name__)

# Content-free field on assistant, tool-call and compaction-summary events.
HARNESS_RESPONSE_ID_EVENT_FIELD = "harness_response_id"
# Key of the final stream chunk.
HARNESS_CHUNK_KEY = "harness"
HARNESS_AFTER_COMPACTION_KWARG = "cognis_harness_after_compaction"
HARNESS_COMPACT_KWARG = "cognis_harness_compact"
HARNESS_CACHE_TTL_KWARG = "cognis_harness_cache_ttl"
HARNESS_REQUEST_KWARGS = (
    HARNESS_AFTER_COMPACTION_KWARG,
    HARNESS_COMPACT_KWARG,
    HARNESS_CACHE_TTL_KWARG,
)

_RESPONSE_EVENT_TYPES = frozenset({"assistant_message", "assistant_thinking", "tool_call"})
# Ending a session kills one process; the close runs beside the caller's result.
_CLOSE_SECONDS = 5.0


def harness_owns_context(model_info: Any) -> bool:
    """Return whether the model's harness, not Cognis, bounds its context."""

    return getattr(model_info, "context_owner", None) == "harness"


@dataclass(frozen=True, slots=True)
class HarnessExchange:
    """What the final chunk of a harness response reports."""

    response_id: str | None
    compaction_summaries: tuple[str, ...] = ()
    # The epoch the exchange held its harness session with.
    epoch: int | None = None

    @classmethod
    def from_chunk(cls, raw: Any) -> HarnessExchange | None:
        """Decode the final chunk's harness entry; other providers send none."""

        if not isinstance(raw, Mapping):
            return None
        response_id = raw.get("response_id")
        summaries: list[str] = []
        for item in raw.get("compactions") or ():
            summary = item.get("summary") if isinstance(item, Mapping) else item
            if isinstance(summary, str) and summary.strip():
                summaries.append(summary.strip())
        epoch = raw.get("epoch")
        return cls(
            response_id if isinstance(response_id, str) and response_id else None,
            tuple(summaries),
            epoch if isinstance(epoch, int) else None,
        )


@dataclass(frozen=True, slots=True)
class NativeCompaction:
    """The turn's last native compaction, waiting for the rotation at its end.

    ``anchors`` are the harness responses the exchange started from, newest first:
    everything recorded after the newest was its input. An empty response has no
    event, so the newest one that was recorded marks the boundary.
    """

    session_id: str
    summary: str
    anchors: tuple[str, ...]
    response_id: str | None


def after_compaction_messages(
    messages: Sequence[dict[str, Any]], *, todos_reminder: str | None
) -> list[dict[str, Any]]:
    """Return the controller state a harness must see again after it compacted.

    Built from the live transcript and the turn's todos, so it costs no read.
    """

    contents = latest_loaded_skills(messages)
    if todos_reminder:
        contents.append(todos_reminder)
    policy = latest_current_policy(messages)
    if policy is not None:
        contents.append(policy["content"])
    return [{"role": "system", "content": content} for content in contents]


def harness_request_kwargs(
    messages: Sequence[dict[str, Any]],
    *,
    todos_reminder: str | None,
    cache_ttl: Literal["5m", "1h"],
    compact: bool = False,
) -> dict[str, Any]:
    """Return the options only a request to a harness carries.

    ``cache_ttl`` is the lifetime of the prompt cache its process writes. ``compact``
    asks the harness to compact and return its summary as the answer.
    """

    return {
        HARNESS_AFTER_COMPACTION_KWARG: after_compaction_messages(
            messages, todos_reminder=todos_reminder
        ),
        HARNESS_CACHE_TTL_KWARG: cache_ttl,
        **({HARNESS_COMPACT_KWARG: True} if compact else {}),
    }


def harness_session_cache_ttl(ctx: Any) -> Literal["5m", "1h"]:
    """Return the cache lifetime of the harness process behind ``ctx``'s session.

    Cognis's own rule with one lifetime per process: an hour for a primary agent's
    conversation, five minutes for the rest. A child repeats its parent's start but ends
    soon. The lifetimes of a model's settings are for the markers Cognis places; a harness
    model hides them, so they do not apply here.
    """

    primary = primary_conversation(ctx) and ctx.session.parent_session_id is None
    return "1h" if primary else "5m"


def harness_request_messages(
    messages: Sequence[dict[str, Any]], *, strip: Callable[[dict[str, Any]], dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the transcript as a harness reads it.

    ``strip`` removes the controller's markers; the response ID goes along under
    its public name. The compaction summary at the end of the prefix is history, so
    it becomes a message of its own and takes the prefix's response ID with it.
    Per-message effort changes belong to another transport.
    """

    outgoing = []
    for message in messages:
        if REASONING_EFFORT_SETTING in message:
            continue
        rendered = strip(message)
        summary_start = message.get(PREFIX_SUMMARY_START)
        if summary_start is not None:
            content = rendered["content"]
            outgoing.append({**rendered, "content": content[:summary_start].rstrip()})
            rendered["content"] = content[summary_start:]
        if response_id := message.get(HARNESS_RESPONSE_ID):
            rendered[HARNESS_RESPONSE_ID_EVENT_FIELD] = response_id
        outgoing.append(rendered)
    return outgoing


def harness_response_ids(messages: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Return the harness responses a transcript contains, newest first."""

    return tuple(
        value for message in reversed(messages) if (value := message.get(HARNESS_RESPONSE_ID))
    )


async def request_harness_summary(
    llm: Any, messages: Sequence[dict[str, Any]], **kwargs: Any
) -> str:
    """Ask for a compaction summary through the stream, the harness's only entry point."""

    parts: list[str] = []
    async with aclosing(llm.stream_generate(messages, **kwargs)) as stream:
        async for chunk in stream:
            for choice in chunk.get("choices") or ():
                text = (choice.get("delta") or {}).get("content")
                if isinstance(text, str):
                    parts.append(text)
    return "".join(parts)


def event_harness_response_id(event: Any) -> str | None:
    """Return the harness response that produced an event."""

    data = event.get("data") if isinstance(event, Mapping) else getattr(event, "data", None)
    value = data.get(HARNESS_RESPONSE_ID_EVENT_FIELD) if isinstance(data, Mapping) else None
    return value if isinstance(value, str) and value else None


def last_event_harness_response_id(events: Sequence[Any]) -> str | None:
    """Return the newest harness response recorded in ``events``."""

    return next(
        (value for event in reversed(events) if (value := event_harness_response_id(event))), None
    )


def summary_harness_response_id(session_cache: Any, session_id: str) -> str | None:
    """Return the anchor that only the session's compaction summary still carries."""

    read = getattr(session_cache, "get_summary_harness_response_id", None)
    value = read(session_id) if callable(read) else None
    return value if isinstance(value, str) else None


def summary_anchor_data(result: Any) -> dict[str, str]:
    """Return the anchor field of a compaction summary event.

    Only a summary whose preserved events lost the anchor carries it.
    """

    response_id = getattr(result, "harness_response_id", None)
    if response_id is None or last_event_harness_response_id(result.preserved_tail_events):
        return {}
    return {HARNESS_RESPONSE_ID_EVENT_FIELD: response_id}


def native_compaction_tail_start(
    events: Sequence[Any], *, anchors: Sequence[str], response_id: str | None
) -> int | None:
    """Return the index where the input of a compacting exchange starts.

    The input is everything after the anchored response. Tool results need their
    calls, so a response that called tools stays with its results. A session
    without an anchor got its whole history as input; the newest input then starts
    after the last response before the one that reported the compaction. Returns
    ``None`` when the events do not show the boundary.
    """

    if anchors:
        recorded = {event_harness_response_id(event) for event in events}
        anchor = next((value for value in anchors if value in recorded), None)
        if anchor is None:
            return None
        owned = [
            index
            for index, event in enumerate(events)
            if event_harness_response_id(event) == anchor
        ]
        last = owned[-1]
    else:
        end = next(
            (
                index
                for index, event in enumerate(events)
                if response_id is not None and event_harness_response_id(event) == response_id
            ),
            None,
        )
        if end is None:
            return None
        while end > 0 and _event_type(events[end - 1]) == "assistant_thinking":
            end -= 1
        previous = next(
            (
                index
                for index in range(end - 1, -1, -1)
                if _event_type(events[index]) in _RESPONSE_EVENT_TYPES
            ),
            None,
        )
        if previous is None:
            return None
        last = previous
        owned = [last]
    if not any(_event_type(events[index]) == "tool_call" for index in owned):
        return last + 1
    return _response_start(events, owned[0])


def _event_type(event: Any) -> Any:
    return getattr(event, "type", None)


def _response_start(events: Sequence[Any], index: int) -> int:
    """Return where the response that contains ``index`` starts."""

    start = index
    response_id = event_harness_response_id(events[index])
    # Thinking events carry no ID. Without one on the call itself, another provider's
    # response is only delimited by the events around it.
    while start > 0 and _event_type(events[start - 1]) in _RESPONSE_EVENT_TYPES:
        previous = events[start - 1]
        if event_harness_response_id(previous) != response_id and (
            _event_type(previous) != "assistant_thinking"
        ):
            break
        start -= 1
    return start


async def rebind_harness_session(llm: Any, old_session_id: str, new_session_id: str) -> None:
    """Move the harness session to the rotated Cognis session.

    Best effort: the rotation is already committed, and without the row the
    harness session is rebuilt from the Intaris history.
    """

    rebind = getattr(llm, "rebind_harness_session", None)
    if not callable(rebind):
        return
    try:
        await rebind(old_session_id, new_session_id)
    except Exception as exc:
        logger.warning(
            "harness: session rebind failed; the next request rebuilds it",
            extra={
                "extra_data": {
                    "session_id": new_session_id,
                    "previous_session_id": old_session_id,
                    "error_type": type(exc).__name__,
                }
            },
        )


async def close_harness_session(llm: Any, session_id: str, epoch: int) -> None:
    """End the live harness session that a finished turn's last exchange held at ``epoch``.

    Best effort: a later turn resumes from the stored transcript, and a session that
    stays open ends when its executor finds it idle.
    """

    close = getattr(llm, "close_harness_session", None)
    if not callable(close):
        return
    try:
        async with asyncio.timeout(_CLOSE_SECONDS):
            await close(session_id, epoch)
    except Exception as exc:
        logger.warning(
            "harness: session close failed; the executor closes it when idle",
            extra={"extra_data": {"session_id": session_id, "error_type": type(exc).__name__}},
        )
