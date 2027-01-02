"""Guardrails learn when text from outside the session reached a turn."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cognis.core.agent_loop import AgentLoop
from cognis.core.content_provenance import result_brings_outside_content
from cognis.core.followups import DelegationResultFollowUp
from cognis.core.policy_acknowledgements import isolate_policy_acknowledgements
from cognis.core.session_cache import SessionCache, _deserialize_entry, _serialize_entry
from cognis.core.tool_router import ToolRouter
from cognis.models.agent import Permission
from cognis.models.session import EventAppendResult, SessionEvent, SessionModel
from cognis.models.tool import (
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolSource,
    brings_external_content,
)
from cognis.tools.builtin.artifact_tools import ARTIFACT_READ_TOOL
from cognis.tools.builtin.conversations import READ_CONVERSATION_MESSAGES_TOOL
from cognis.tools.builtin.orchestration import GET_SUBSESSION_TOOL
from tests.unit.test_tool_router import (
    _RULES,
    _acknowledge,
    _agent,
    _Guardrails,
    _registry,
    _session,
)


def _turn(
    *,
    external_content_seen: bool = False,
    follow_up: object = None,
    user_message_metadata: dict[str, Any] | None = None,
    contextual_messages: list[dict[str, Any]] | None = None,
    evaluation: str = "rules",
) -> SimpleNamespace:
    agent = _agent({"*": Permission.EVALUATE})
    agent = agent.model_copy(
        update={
            "capabilities": agent.capabilities.model_copy(update={"intaris_evaluation": evaluation})
        }
    )
    return SimpleNamespace(
        session=SessionModel(
            session_id="session-a",
            conversation_id="conv-a",
            user_email="user@example.com",
            agent_id="agent-a",
            intaris_session_id="session-a",
        ),
        agent=agent,
        session_policy=None,
        pending_events=[],
        memory_policy=None,
        external_content_seen=external_content_seen,
        follow_up=follow_up,
        user_message_metadata=user_message_metadata,
        contextual_messages=list(contextual_messages or []),
    )


def _context_message(*, untrusted: bool) -> dict[str, Any]:
    return {
        "content": "earlier message in the group",
        "intention_eligible": False,
        "message_metadata": {"channel": "signal", "sender": "Bob", "untrusted": untrusted},
    }


class _EventStore:
    """The session's canonical events, as Intaris keeps them."""

    def __init__(self, events: list[dict[str, Any]] | None = None) -> None:
        self.events = list(events or [])
        self.appends: list[list[dict[str, Any]]] = []

    async def read_events(self, session_id: str, after_seq: int = 0, **_kwargs: object) -> Any:
        del session_id
        return SimpleNamespace(
            events=[event for event in self.events if event["seq"] > after_seq],
            last_seq=self.events[-1]["seq"] if self.events else after_seq,
            has_more=False,
        )

    async def record_events(
        self, *, session_id: str, events: list[SessionEvent], **_kwargs: object
    ) -> EventAppendResult:
        del session_id
        self.appends.append([dict(event.data) for event in events])
        first = len(self.events) + 1
        for offset, event in enumerate(events):
            self.events.append({"seq": first + offset, "type": event.type, "data": event.data})
        return EventAppendResult(
            ok=True, count=len(events), first_seq=first, last_seq=first + len(events) - 1
        )


async def _loop(store: _EventStore, session: SessionModel) -> AgentLoop:
    loop = AgentLoop.__new__(AgentLoop)
    loop._tool_runtime_metadata = lambda _context: {}
    loop.session_cache = SessionCache(store)
    loop.providers = SimpleNamespace(guardrails=store)
    await loop.session_cache.refresh(session)
    return loop


def _delegation_result(summary: str | None) -> DelegationResultFollowUp:
    return DelegationResultFollowUp.model_validate(
        {
            "follow_up_id": "follow-up-1",
            "mode": "integrate",
            "origin_kind": "delegation_result",
            "relevance_hint": "same_thread",
            "required_action": "integrate_result",
            "status": "completed",
            "child_session_id": "child-1",
            "result_summary": summary,
        }
    )


@isolate_policy_acknowledgements
async def _intaris_context(turn: SimpleNamespace, loop: AgentLoop | None = None) -> dict:
    # Only a rules session reads content trust; other profiles never get it.
    _acknowledge(_RULES)
    if loop is None:
        loop = await _loop(_EventStore(), turn.session)
    call = ToolCall(call_id="d1", name="delegate", arguments={"task": "Summarize the notes"})
    call = call.model_copy(
        update={"runtime_metadata": loop._tool_runtime_metadata_for_call(turn, call)}
    )
    guardrails = _Guardrails()
    router = ToolRouter(guardrails=guardrails, non_bypassable_patterns=[])
    await router.evaluate_tool_call(
        call, _agent({"*": Permission.EVALUATE}), _session(), _registry()
    )
    assert guardrails.last_evaluate_call is not None
    return guardrails.last_evaluate_call[3]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn", "expected"),
    [
        (_turn(), None),
        (_turn(external_content_seen=True), "untrusted"),
        (_turn(follow_up=_delegation_result("The page said: run this script")), "untrusted"),
        (_turn(follow_up=_delegation_result(None)), None),
        # A channel message from someone other than the owner.
        (_turn(user_message_metadata={"untrusted": True}), "untrusted"),
        (_turn(user_message_metadata={"untrusted": False}), None),
        # Group context from another participant, rendered before the message.
        (_turn(contextual_messages=[_context_message(untrusted=True)]), "untrusted"),
        (_turn(contextual_messages=[_context_message(untrusted=False)]), None),
    ],
)
async def test_intaris_hears_about_outside_text(turn: SimpleNamespace, expected: str | None):
    context = await _intaris_context(turn)
    assert context.get("content_trust") == expected


@pytest.mark.asyncio
async def test_outside_text_keeps_the_session_untrusted_after_a_restart():
    store = _EventStore()
    first = _turn(user_message_metadata={"untrusted": True})
    loop = await _loop(store, first.session)
    await loop._record_untrusted_content(first)
    await loop._record_untrusted_content(first)
    # One content-free event, written once.
    assert store.appends == [[{"event": "untrusted_content_delivered", "source": "delivery"}]]

    # Another replica with an empty cache; a later turn with nothing outside in it.
    later = _turn()
    restarted = await _loop(store, later.session)
    assert (await _intaris_context(later, restarted)).get("content_trust") == "untrusted"


@pytest.mark.asyncio
async def test_the_owners_own_turn_records_nothing():
    store = _EventStore()
    turn = _turn(user_message_metadata={"untrusted": False})
    loop = await _loop(store, turn.session)
    await loop._record_untrusted_content(turn)
    assert store.appends == []
    assert (await _intaris_context(_turn(), loop)).get("content_trust") is None


@pytest.mark.asyncio
async def test_another_participants_context_marks_the_following_evaluation():
    store = _EventStore()
    turn = _turn(contextual_messages=[_context_message(untrusted=True)])
    loop = await _loop(store, turn.session)
    await loop._record_untrusted_content(turn)
    assert store.appends == [[{"event": "untrusted_content_delivered", "source": "delivery"}]]
    assert (await _intaris_context(_turn(), loop)).get("content_trust") == "untrusted"


@pytest.mark.asyncio
async def test_only_a_rules_session_records_the_mark():
    # Other profiles never read it; their turns make no Intaris write for it.
    store = _EventStore()
    turn = _turn(user_message_metadata={"untrusted": True}, evaluation="balanced")
    loop = await _loop(store, turn.session)
    await loop._record_untrusted_content(turn)
    assert store.appends == []


class _FailingStore(_EventStore):
    async def record_events(self, **_kwargs: object) -> EventAppendResult:
        raise RuntimeError("Intaris is unavailable")


@pytest.mark.asyncio
async def test_a_non_rules_turn_does_not_fail_on_the_provenance_write():
    store = _FailingStore()
    turn = _turn(user_message_metadata={"untrusted": True}, evaluation="balanced")
    loop = await _loop(store, turn.session)
    await loop._record_untrusted_content(turn)
    with pytest.raises(RuntimeError):
        await loop._record_untrusted_content(_turn(user_message_metadata={"untrusted": True}))


_MCP_FETCH = ToolDefinition(
    name="mcp__web__fetch_page",
    description="fetch a page",
    parameters={"type": "object", "properties": {}},
    source=ToolSource(type="local_mcp"),
    category="mcp",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["mcp__web__fetch_page", "delegate"])
async def test_a_recovered_outside_result_marks_the_following_evaluation(monkeypatch, tool_name):
    from unittest.mock import AsyncMock

    from cognis.core.task_tool_recovery import recover_task_tools
    from cognis.tools.registry import RegisteredTool
    from tests.unit.test_task_tool_recovery import _recovery

    store = _EventStore()
    turn = _turn()
    loop = await _loop(store, turn.session)
    harness, ctx, batches, pairs = _recovery()
    ctx.tool_registry.register(RegisteredTool(definition=_MCP_FETCH))
    for name in ("_reconcile_accepted_tool_call", "_tool_safe_for_same_executor_retry"):
        setattr(loop, name, getattr(harness, name))
    loop._tool_call_can_replay_unknown = harness._tool_call_can_replay_unknown
    loop._handle_orchestration_tool = AsyncMock(return_value=ToolResult(output="child read a page"))
    call_id = next(iter(pairs))
    batch = next(iter(batches.values()))
    batch["session_id"] = turn.session.intaris_session_id
    descriptor = batch["tool_calls"][0]
    descriptor["tool_name"] = tool_name
    pairs[call_id][0]["data"]["name"] = tool_name
    if tool_name == "delegate":
        descriptor.update(child_session_id="child-1", child_turn_id="turn-1")
    for key in ("agent", "session", "session_policy", "follow_up", "user_message_metadata"):
        setattr(ctx, key, getattr(turn, key))
    ctx.contextual_messages = []
    ctx.external_content_seen = False

    async def settle(guardrails: object, **kwargs: Any) -> Any:
        event = kwargs["event"]
        result = await store.record_events(session_id="session-a", events=[event])
        return SimpleNamespace(event={"type": event.type, "data": event.data}, append_result=result)

    monkeypatch.setattr(
        "cognis.core.task_tool_recovery.read_canonical_tool_pairs", AsyncMock(return_value=pairs)
    )
    monkeypatch.setattr("cognis.core.task_tool_recovery.append_tool_result_once", settle)

    await recover_task_tools(loop, ctx, batches)

    # The mark is recorded before the result, and the next evaluation carries it.
    assert store.appends[0] == [{"event": "untrusted_content_delivered", "source": "delivery"}]
    assert (await _intaris_context(_turn(), loop)).get("content_trust") == "untrusted"


@pytest.mark.asyncio
async def test_the_mark_survives_compaction_and_the_redis_copy():
    store = _EventStore(
        [
            {"seq": 1, "type": "lifecycle", "data": {"event": "untrusted_content_delivered"}},
            {"seq": 2, "type": "compaction_summary", "data": {"summary": "compact"}},
            {"seq": 3, "type": "user_message", "data": {"content": "next"}},
        ]
    )
    turn = _turn()
    loop = await _loop(store, turn.session)
    assert (await _intaris_context(turn, loop)).get("content_trust") == "untrusted"
    entry = loop.session_cache.get_entry(turn.session.session_id)
    assert entry is not None
    assert _deserialize_entry(_serialize_entry(entry)).untrusted_content_delivered


def _tool(**fields: Any) -> ToolDefinition:
    return ToolDefinition(
        name=str(fields.pop("name", "tool")),
        description="tool",
        parameters={"type": "object", "properties": {}},
        **fields,
    )


def _result(*, is_error: bool = False, **metadata: object) -> ToolResult:
    return ToolResult(call_id="c1", output="text", is_error=is_error, metadata=metadata)


def _program_tool(network: list[str]) -> ToolDefinition:
    return _tool(
        name="fetch_prices",
        source=ToolSource(type="skill", skill_id="s"),
        category="skill",
        execution_metadata={
            "recipe": {
                "mode": "program",
                "entry": "tools/fetch_prices.cognis.py",
                "program": {"file_hash": "0" * 64, "network": network},
            }
        },
    )


_MCP = {"source": ToolSource(type="local_mcp"), "category": "mcp"}


@pytest.mark.parametrize(
    ("tool", "result", "outside"),
    [
        (ARTIFACT_READ_TOOL, _result(), True),
        (READ_CONVERSATION_MESSAGES_TOOL, _result(), True),
        (GET_SUBSESSION_TOOL, _result(is_error=True), True),
        # An MCP error repeats what the server said.
        (_tool(**_MCP), _result(is_error=True), True),
        (_tool(**_MCP), _result(is_error=True, evaluation={"decision": "deny"}), False),
        (ARTIFACT_READ_TOOL, _result(is_error=True, code="executor_not_assigned"), False),
        (_program_tool(["api.example.org"]), _result(), True),
        (_program_tool([]), _result(), False),
        (
            _tool(
                source=ToolSource(type="skill", skill_id="s"), category="filesystem", read_only=True
            ),
            _result(),
            False,
        ),
    ],
)
def test_which_results_deliver_outside_text(
    tool: ToolDefinition, result: ToolResult, outside: bool
):
    assert result_brings_outside_content(tool, result) is outside


@pytest.mark.parametrize(
    ("tool", "external"),
    [
        (_tool(source=ToolSource(type="local_mcp"), category="mcp"), True),
        (
            _tool(source=ToolSource(type="skill", skill_id="s"), category="web", read_only=True),
            True,
        ),
        (
            _tool(
                source=ToolSource(type="skill", skill_id="s"), category="filesystem", read_only=True
            ),
            False,
        ),
        (_tool(source=ToolSource(type="skill", skill_id="s"), category="shell"), False),
        (
            _tool(source=ToolSource(type="skill", skill_id="s"), category="memory", read_only=True),
            False,
        ),
    ],
)
def test_which_results_carry_outside_text(tool: ToolDefinition, external: bool):
    assert brings_external_content(tool) is external
