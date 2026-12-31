"""The final answer of a chain of turns, found in its canonical Intaris events.

A remote person gets the final answer and nothing that led to it, so this decides what is
sent out. It keeps only references; the text is read again when somebody asks for it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from cognis.models.session import next_event_page_after_seq

# On an assistant message that the output limit cut off. The next one continues it.
OUTPUT_LIMIT_REACHED: Final = "output_limit_reached"
_TYPES: Final = ["assistant_message", "tool_call", "lifecycle"]
_PAGE: Final = 500


@dataclass(slots=True)
class Answer:
    """Where the answer is and what the turns presented with it."""

    # ``(Intaris session ID, sequence)`` of every part, in order.
    parts: list[tuple[str, int]] = field(default_factory=list)
    # Artifact and deliverable IDs, in the order they were presented.
    presented: list[str] = field(default_factory=list)
    # Whether the output limit cut the last part off and nothing continued it.
    incomplete: bool = False


async def find_answer(
    guardrails: Any, session_ids: Sequence[str], turn_ids: Sequence[str]
) -> Answer:
    """Find the final answer of these turns, which are one piece of work.

    ``session_ids`` are the Intaris sessions of the conversation, the oldest first.
    """
    answer = Answer()
    turns = set(turn_ids)
    for session_id in session_ids:
        after = 0
        while True:
            page = await guardrails.read_events(
                session_id=session_id, after_seq=after, limit=_PAGE, types=_TYPES
            )
            for event in page.events:
                kind, seq, data = _fields(event)
                # Compaction copies the last events into the next session.
                if data.get("turn_id") in turns and data.get("compaction_tail") is not True:
                    _follow(answer, kind, (session_id, seq), data)
            following = next_event_page_after_seq(page, after)
            if following is None:
                break
            after = following
    return answer


async def read_answer(guardrails: Any, parts: Sequence[tuple[str, int]]) -> str:
    """Read the text of an answer that :func:`find_answer` found."""
    texts: dict[tuple[str, int], str] = {}
    for session_id in dict.fromkeys(session_id for session_id, _ in parts):
        page = await guardrails.read_events(
            session_id=session_id, seqs=[seq for owner, seq in parts if owner == session_id]
        )
        for event in page.events:
            _, seq, data = _fields(event)
            texts[session_id, seq] = str(data.get("content") or "")
    return "".join(texts[part] for part in parts)


def _fields(event: Any) -> tuple[str, int, dict[str, Any]]:
    if isinstance(event, dict):
        return event["type"], event["seq"], event.get("data") or {}
    return event.type, event.seq, event.data or {}


def _follow(answer: Answer, kind: str, where: tuple[str, int], data: dict[str, Any]) -> None:
    if kind == "tool_call":
        # What was said before a tool ran was no final answer.
        answer.parts, answer.incomplete = [], False
        return
    if kind == "lifecycle":
        if data.get("event") == "assistant_deliverable":
            _present(answer, data.get("deliverable_id"))
        return
    attachments = data.get("attachments")
    if attachments:
        # Repeats the text that it belongs to.
        for attachment in attachments:
            _present(answer, attachment.get("artifact_id"))
        return
    if data.get("partial"):
        # An interruption cut it off. Whoever goes on writes the whole answer again; the
        # agent is told so (``context._build_a2a_context_info``).
        answer.parts, answer.incomplete = [], False
        return
    if not data.get("content"):
        return
    if answer.incomplete or data.get("content_is_delta") is True:
        answer.parts.append(where)
    else:
        answer.parts = [where]
    answer.incomplete = data.get(OUTPUT_LIMIT_REACHED) is True


def _present(answer: Answer, content_id: Any) -> None:
    if isinstance(content_id, str) and content_id not in answer.presented:
        answer.presented.append(content_id)
