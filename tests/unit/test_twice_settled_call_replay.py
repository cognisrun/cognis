"""Replay of a call that was rejected and then cancelled with its batch.

Sessions recorded before every call had exactly one result can hold two different
ones. The conversation continues only when both say that the call never ran.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from cognis.core.context import events_to_messages
from cognis.core.tool_result_settlement import CanonicalToolHistoryError
from tests.unit.test_tool_batch_settlement import (
    _PRODUCTION_BATCH,
    CANCELLED,
    PUBLISH,
    REPEATED,
    _recorded_results,
    _ReplicaIntaris,
    _run_turn,
    _ScriptedLLM,
)


async def _twice_settled_history(native: bool) -> _ReplicaIntaris:
    """The production history: the suppressed call was cancelled with its batch."""

    intaris = _ReplicaIntaris([])
    first = [("call_publish", "artifact_publish", PUBLISH)]
    llm = _ScriptedLLM([first, _PRODUCTION_BATCH, "Checked."], native=native)
    await _run_turn(intaris, llm, turn_id="turn_checks")
    (suppressed,) = _recorded_results(intaris)["call_republish"]
    cancelled = {
        "status": "cancelled",
        "reason": CANCELLED,
        "message": "This tool call was not executed.",
    }
    # The turn failed on its next request, right after the cancelled batch.
    end = 1 + max(
        index
        for index, event in enumerate(intaris.events)
        if event["type"] == "tool_result" and event["data"]["call_id"] == "call_bash"
    )
    second = {**suppressed, "result": json.dumps(cancelled), "protect_from_pruning": False}
    intaris.events = [
        *intaris.events[:end],
        {"seq": end + 1, "type": "tool_result", "data": second},
    ]
    return intaris


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False], ids=["native", "generic"])
async def test_a_conversation_with_a_twice_settled_unexecuted_call_continues(native: bool) -> None:
    intaris = await _twice_settled_history(native)
    llm = _ScriptedLLM(["Continued."], native=native)

    output, _ = await _run_turn(intaris, llm, turn_id="turn_next")

    assert output.content == "Continued."
    (kept,) = [
        message
        for message in llm.requests[-1]
        if message.get("role") == "tool" and message.get("tool_call_id") == "call_republish"
    ]
    assert json.loads(kept["content"])["reason"] == REPEATED


_EXECUTED_COPY = {"result": "published art_1", "is_error": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("position", "changes"),
    [
        pytest.param(0, _EXECUTED_COPY, id="executed-then-cancelled"),
        pytest.param(1, _EXECUTED_COPY, id="rejected-then-executed"),
        # Output of an execution stays one even when it repeats controller text.
        pytest.param(1, {"execution_outcome": {"status": "failed"}}, id="execution-record"),
        pytest.param(0, {"execution_outcome": {"status": "failed"}}, id="first-execution-record"),
        pytest.param(1, {"duration_ms": 12}, id="measured-duration"),
        pytest.param(1, {"recovery_call_id": "call_republish"}, id="saved-output-reference"),
        pytest.param(0, {"has_full_output": True}, id="saved-output"),
        pytest.param(0, {"ambiguity": {"call_id": "call_republish"}}, id="ambiguous"),
        pytest.param(1, {"recovery": True, "uncertain": True}, id="recovered-as-uncertain"),
        pytest.param(
            0,
            {"result": '{"status": "retry", "reason": "project_instructions_loaded"}'},
            id="another-controller-result",
        ),
    ],
)
async def test_replay_never_drops_a_result_that_may_come_from_an_execution(
    position: int, changes: dict[str, Any]
) -> None:
    intaris = await _twice_settled_history(native=False)
    _recorded_results(intaris)["call_republish"][position].update(changes)

    with pytest.raises(CanonicalToolHistoryError, match="conflicting duplicate"):
        events_to_messages(intaris.events)
