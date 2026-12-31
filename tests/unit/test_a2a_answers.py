"""Which events of a turn are its final answer."""

from __future__ import annotations

from typing import Any

import pytest

from cognis.core.a2a.answers import find_answer, read_answer
from cognis.models.session import EventReadResult


class Events:
    """One session whose events come in pages of two."""

    def __init__(self, *events: dict[str, Any]) -> None:
        self.events = [
            {"seq": seq, "type": event.pop("type", "assistant_message"), "data": event}
            for seq, event in enumerate(events, start=1)
        ]

    async def read_events(
        self, session_id: str, after_seq: int = 0, seqs: Any = None, **_: Any
    ) -> EventReadResult:
        found = [
            event
            for event in self.events
            if (event["seq"] in seqs if seqs else event["seq"] > after_seq)
        ]
        page = found if seqs else found[:2]
        return EventReadResult(events=page, last_seq=len(self.events), has_more=page != found)


def text(content: str, turn: str = "t1", **fields: Any) -> dict[str, Any]:
    return {"content": content, "turn_id": turn, **fields}


def used_tool(turn: str = "t1") -> dict[str, Any]:
    return {"type": "tool_call", "turn_id": turn}


CUT = {"output_limit_reached": True}


@pytest.mark.parametrize(
    ("events", "answer", "incomplete"),
    [
        ([text("One."), used_tool(), text("Two.")], "Two.", False),
        ([text("One."), text("Two.", turn="t2")], "Two.", False),
        ([text("One."), text("Other.", turn="foreign")], "One.", False),
        ([text("One."), used_tool()], "", False),
        ([text("A", **CUT), text("B", content_is_delta=True, **CUT), text("C")], "ABC", False),
        ([text("A", **CUT), text("B", turn="t2")], "AB", False),
        ([text("A", **CUT)], "A", True),
        ([text("A", **CUT), text("half", partial=True), text("All.", turn="t2")], "All.", False),
        ([text("half", partial=True)], "", False),
        ([text("One."), text("One.", compaction_tail=True)], "One.", False),
        ([text("One."), text("One.", attachments=[{"artifact_id": "art_1"}])], "One.", False),
    ],
)
async def test_only_what_ends_the_last_turn_is_the_answer(
    events: list[dict[str, Any]], answer: str, incomplete: bool
) -> None:
    session = Events(*events)
    found = await find_answer(session, ["s1"], ["t1", "t2"])
    assert (await read_answer(session, found.parts), found.incomplete) == (answer, incomplete)


async def test_what_the_turns_presented_is_listed_once_and_in_order() -> None:
    session = Events(
        {"type": "lifecycle", "event": "assistant_deliverable", "deliverable_id": "dlv_1"}
        | {"turn_id": "t1"},
        used_tool(),
        text("Done."),
        text("Done.", attachments=[{"artifact_id": "art_1"}, {"artifact_id": "dlv_1"}]),
    )
    assert (await find_answer(session, ["s1"], ["t1"])).presented == ["dlv_1", "art_1"]
