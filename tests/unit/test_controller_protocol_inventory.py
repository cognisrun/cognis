"""Controller protocol coverage through the agent-loop dispatch boundary."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from cognis.core.agent_loop import (
    CHAT_POLICY,
    CONTROLLER_TOOL_SURFACE_DIRECT_CHAT,
    AgentLoop,
    PauseWaiter,
    SessionLock,
    StepContext,
    _replayed_write_deliverable_validation_fingerprints,
    _replayed_write_deliverable_validation_receipts,
    _resolve_call_tool_envelope,
)
from cognis.core.tool_router import ToolRouter
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.deliverable import Deliverable
from cognis.models.session import ConversationContext, ConversationModel
from cognis.models.tool import ToolCall, ToolDefinition, ToolResult, ToolSource
from cognis.models.workflow import StepDefinition
from cognis.providers.memory.backends import MemoryBackends
from cognis.tools.builtin.skill_management import SKILL_LOAD_TOOL, _load_skill_template
from cognis.tools.builtin.tool_search import VALIDATE_TOOL_CALL_TOOL, search_inventory
from cognis.tools.introspection import describe_available_tool
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.conftest import add_tool_output_conversation, make_tool_output_store
from tests.unit.test_agent_loop import (
    _AnswerableCommentsAgents,
    _FakeContextAssembler,
    _NoopEventBus,
    _NoopGuardrails,
    _NoopRememberQueue,
    _NoopSessionCache,
    _NoopSessionManager,
    _SessionStub,
    _SingleTextLLM,
    _test_model_info,
)


def _context() -> StepContext:
    return StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_SessionStub(
            session_id="session-protocol",
            intaris_session_id="session-protocol",
            mnemory_session_id=None,
            user_email="user@example.com",
            agent_id="agent-protocol",
        ),
        conversation=ConversationModel(
            conversation_id="conversation-protocol",
            user_email="user@example.com",
            agent_id="agent-protocol",
            context=ConversationContext(type="web"),
        ),
        agent=AgentDefinition(
            agent_id="agent-protocol",
            owner_email="user@example.com",
            name="Protocol tests",
            tools={
                "builtin_tools": [
                    "search_tools",
                    "describe_tool",
                    "validate_tool_call",
                    "call_tool",
                    "write_deliverable",
                ]
            },
        ),
        policy=CHAT_POLICY,
        controller_tool_surface=CONTROLLER_TOOL_SURFACE_DIRECT_CHAT,
        tool_registry=ToolRegistry(),
    )


def _loop(llm=None) -> AgentLoop:
    loop = AgentLoop(
        providers=SimpleNamespace(
            memory=MemoryBackends({}), llm=llm or _SingleTextLLM(), guardrails=_NoopGuardrails()
        ),
        context_assembler=_FakeContextAssembler(),
        tool_router=SimpleNamespace(),
        session_manager=_NoopSessionManager(),
        session_cache=_NoopSessionCache(),
        compaction_strategy=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    loop._get_model_info = lambda *args, **kwargs: _test_model_info()
    loop._stale_session_step_output = AsyncMock(return_value=None)
    return loop


@pytest.mark.parametrize("restriction", ["allowed", "disabled", "denied", "hard_surface"])
def test_controller_protocol_inventory_respects_authorization(restriction):
    ctx = _context()
    if restriction == "disabled":
        ctx.agent.tools["builtin_tools"].remove("validate_tool_call")
    elif restriction == "denied":
        ctx.agent.permissions = AgentPermissions(denied_tools=["validate_tool_call"])
    loop = _loop()
    schemas = loop._build_controller_tool_exposure(ctx).schemas
    if restriction == "hard_surface":
        schemas = [s for s in schemas if s["function"]["name"] != "validate_tool_call"]
    tools = loop._introspection_tools(ctx, [], controller_tool_schemas=schemas)
    present = restriction == "allowed"
    assert (
        any(
            match["tool_id"] == "builtin:validate_tool_call"
            for match in search_inventory(tools, query="validate_tool_call", limit=5)
        )
        == present
    )
    described = describe_available_tool(tools, "builtin:validate_tool_call")
    assert described["valid"] == present
    envelope = ToolCall(
        call_id="call-validator",
        name="call_tool",
        arguments={"tool": "builtin:validate_tool_call", "arguments": {}},
    )
    assert (_resolve_call_tool_envelope(envelope, tools) is not None) == present


class _ProtocolLLM(_SingleTextLLM):
    def __init__(self, calls):
        self.calls = iter(calls)
        self.results = {}
        self.schemas = []
        self.messages = []

    async def stream_generate(self, messages, tools=None, **kwargs):
        self.messages = messages
        for message in messages:
            if message.get("role") == "tool":
                self.results[message["tool_call_id"]] = json.loads(message["content"])
        self.schemas.append(tools)
        call = next(self.calls, None)
        delta = {"tool_calls": [{"index": 0, **call}]} if call else {"content": "Done."}
        yield {"choices": [{"delta": delta}]}


class _RawResultLLM(_ProtocolLLM):
    async def stream_generate(self, messages, tools=None, **kwargs):
        for message in messages:
            if message.get("role") == "tool":
                self.results[message["tool_call_id"]] = message["content"]
        call = next(self.calls, None)
        delta = {"tool_calls": [{"index": 0, **call}]} if call else {"content": "Done."}
        yield {"choices": [{"delta": delta}]}


def _call(call_id, name, arguments):
    return {"id": call_id, "function": {"name": name, "arguments": json.dumps(arguments)}}


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_discovered_controller_preflight_then_rich_write_is_session_local(wrapped):
    arguments = {
        "action": "rich",
        "payload": {
            "version": 1,
            "title": "Protocol regression",
            "blocks": [{"type": "markdown", "content": "Validated local output."}],
        },
    }
    validation = {"tool": "write_deliverable", "arguments": arguments}
    validation_call = (
        _call(
            "validate-local",
            "call_tool",
            {"tool": "builtin:validate_tool_call", "arguments": validation},
        )
        if wrapped
        else _call("validate-local", "validate_tool_call", validation)
    )
    llm = _ProtocolLLM(
        [
            _call("find-validator", "search_tools", {"query": "validate_tool_call"}),
            _call("describe-validator", "describe_tool", {"tool": "builtin:validate_tool_call"}),
            validation_call,
            _call(
                "write-local",
                "call_tool",
                {"tool": "builtin:write_deliverable", "arguments": arguments},
            ),
        ]
    )
    loop = _loop(llm)
    ctx = _context()
    writer = AsyncMock(
        return_value=Deliverable(
            deliverable_id="dlv-protocol",
            agent_id=ctx.agent.agent_id,
            conversation_id=ctx.conversation.conversation_id,
            version=1,
            content="Validated local output.",
        )
    )
    with patch.object(loop, "_write_step_deliverable", writer):
        output = await loop.run_step(ctx)
    assert output is not None and output.error is None, output
    assert "find-validator" in llm.results, (output, llm.schemas, llm.results)
    assert any(
        match["tool_id"] == "builtin:validate_tool_call"
        for match in llm.results["find-validator"]["matches"]
    )
    assert llm.results["describe-validator"]["valid"] is True
    assert llm.results["validate-local"]["valid"] is True, llm.results["validate-local"]
    assert llm.results["write-local"]["status"] == "buffered"
    writer.assert_awaited_once()
    assert _replayed_write_deliverable_validation_fingerprints(llm.messages) == (
        set(ctx.validated_write_deliverable_states)
    )
    assert _replayed_write_deliverable_validation_receipts(llm.messages) == (
        ctx.validated_write_deliverable_states
    )
    assert all(
        any(t["function"]["name"] == VALIDATE_TOOL_CALL_TOOL.name for t in schemas)
        for schemas in llm.schemas
    )

    # A fresh session can write without a receipt.
    other = _context()
    other.session.session_id = "session-other"
    other.session.intaris_session_id = "session-other"
    other_llm = _ProtocolLLM(
        [
            _call(
                "write-other",
                "call_tool",
                {"tool": "builtin:write_deliverable", "arguments": arguments},
            ),
        ]
    )
    other_loop = _loop(other_llm)
    with patch.object(other_loop, "_write_step_deliverable", writer):
        await other_loop.run_step(other)
    assert other_llm.results["write-other"]["status"] == "buffered"
    assert writer.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", ["disabled", "denied"])
async def test_unavailable_validator_cannot_be_described_or_called_in_loop(restriction):
    ctx = _context()
    if restriction == "disabled":
        ctx.agent.tools["builtin_tools"].remove("validate_tool_call")
    else:
        ctx.agent.permissions = AgentPermissions(
            tool_permissions={"builtin:validate_tool_call": "deny"}
        )
    llm = _ProtocolLLM(
        [
            _call("find", "search_tools", {"query": "validate_tool_call"}),
            _call("describe", "describe_tool", {"tool": "builtin:validate_tool_call"}),
            _call(
                "invoke",
                "call_tool",
                {
                    "tool": "builtin:validate_tool_call",
                    "arguments": {
                        "tool": "write_deliverable",
                        "arguments": {"content": "No receipt."},
                    },
                },
            ),
        ]
    )
    output = await _loop(llm).run_step(ctx)
    assert output is not None and output.error is None
    assert all(m["tool_id"] != "builtin:validate_tool_call" for m in llm.results["find"]["matches"])
    assert llm.results["describe"]["error"] == "tool_not_available"
    assert llm.results["invoke"]["reason"] == "tool_not_available"
    assert not ctx.validated_write_deliverable_states


@pytest.mark.asyncio
async def test_a_description_part_that_cannot_be_split_is_capped_and_recoverable(tmp_path):
    values = [f"synthetic-value-{index}" for index in range(12_000)]
    ctx = _context()
    ctx.tool_registry.register(
        RegisteredTool(
            definition=ToolDefinition(
                name="pick_value",
                description="Pick one value.",
                parameters={
                    "type": "object",
                    "properties": {"value": {"type": "string", "enum": values}},
                },
                source=ToolSource(type="intaris_mcp", server_name="synthetic"),
            )
        )
    )
    llm = _RawResultLLM(
        [
            _call("outline", "describe_tool", {"tool": "pick_value"}),
            _call(
                "part",
                "describe_tool",
                {"tool": "pick_value", "refs": ["#/properties/value"]},
            ),
        ]
    )
    loop = _loop(llm)
    loop.tool_output_store = store = await make_tool_output_store(tmp_path)
    await add_tool_output_conversation(
        store._session_factory, "conversation-protocol", "user@example.com"
    )

    output = await loop.run_step(ctx)

    assert output is not None and output.error is None
    assert '{"$ref":"#/properties/value"}' in llm.results["outline"]
    assert len(llm.results["part"]) <= 50_000
    assert "read_tool_output" in llm.results["part"]
    saved = await store.read("part", conversation_id="conversation-protocol", limit=20_000)
    assert saved is not None and not saved.has_more
    text = "\n".join(line.split(": ", 1)[1] for line in saved.content.splitlines())
    assert json.loads(text)["parts"]["#/properties/value"]["enum"] == values


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    ["search_tools", "list_credentials", "agent_conversation_get", "feedback_submission_read"],
)
async def test_results_answered_by_the_loop_are_capped_and_recoverable(tmp_path, monkeypatch, name):
    """These tools never pass the router, which caps every other result."""

    rows = [f"synthetic-row-{index} " + "x" * 80 for index in range(1_500)]
    rows[700] = "long-row-start " + "y" * 5_000 + " long-row-end"
    ctx = _context()
    ctx.agent.tools["builtin_tools"].append(name)
    arguments = {
        "search_tools": {"query": "synthetic"},
        "list_credentials": {},
        "agent_conversation_get": {"conversation_id": "conv_child"},
        "feedback_submission_read": {"submission_id": "fbsu_one", "manifest_hash": "a" * 64},
    }[name]
    llm = _RawResultLLM([_call("big", name, arguments)])
    loop = _loop(llm)
    loop.tool_output_store = store = await make_tool_output_store(tmp_path)
    await add_tool_output_conversation(
        store._session_factory, "conversation-protocol", "user@example.com"
    )
    answer = ToolResult(call_id="big", output=json.dumps({"rows": rows}))
    if name == "search_tools":
        monkeypatch.setattr(
            "cognis.core.agent_loop.search_inventory",
            lambda *_args, **_kwargs: [{"tool_id": row, "description": row} for row in rows],
        )
    elif name == "list_credentials":
        ctx.runtime_info = {"executor_owner_email": "user@example.com"}
        loop.providers.credentials = SimpleNamespace(
            list_credentials_for_agent=AsyncMock(
                return_value=[
                    SimpleNamespace(
                        credential_id=f"credential-{index}",
                        kind="token",
                        label=row,
                        description=None,
                        metadata={},
                        source="builtin",
                        field_names=["token"],
                        status="active",
                        expires_at=None,
                    )
                    for index, row in enumerate(rows)
                ]
            )
        )
    elif name == "feedback_submission_read":
        agents = _AnswerableCommentsAgents()
        agents.handle = AsyncMock(return_value=answer)
        loop.configure_feedback_tools(agents)
    else:
        loop._handle_orchestration_tool = AsyncMock(return_value=answer)

    output = await loop.run_step(ctx)

    assert output is not None and output.error is None
    assert rows[0] in llm.results["big"]
    assert len(llm.results["big"]) <= 50_000
    assert "read_tool_output" in llm.results["big"]
    saved = await store.read("big", conversation_id="conversation-protocol", limit=50_000)
    assert saved is not None and not saved.has_more
    text = "".join(line.split(": ", 1)[1] for line in saved.content.splitlines())
    assert [row for row in rows if row not in text] == []


class _TranscriptLLM(_RawResultLLM):
    async def stream_generate(self, messages, tools=None, **kwargs):
        self.messages = [dict(message) for message in messages]
        async for chunk in super().stream_generate(messages, tools, **kwargs):
            yield chunk


@pytest.mark.asyncio
async def test_a_skill_template_opened_twice_stays_in_context_once():
    ctx = _context()
    ctx.tool_registry.register(RegisteredTool(definition=SKILL_LOAD_TOOL, handler=None))
    llm = _TranscriptLLM(
        [
            _call("first", "skill_load", {"skill_id": "skill_catalog", "template": "audit"}),
            _call("second", "skill_load", {"skill": "skill_catalog", "template": "audit"}),
        ]
    )
    loop = _loop(llm)
    router = ToolRouter(guardrails=None)
    result = _load_skill_template(
        "skill_catalog", {"audit": "Count every synthetic exhibit."}, "audit", "version-1"
    )
    loop.tool_router = SimpleNamespace(
        execute=AsyncMock(
            side_effect=lambda *_args, **_kwargs: router._sanitize_result(
                "skill_load", result, 50_000
            )
        ),
        finalize_skill_result=router.finalize_skill_result,
    )

    output = await loop.run_step(ctx)

    assert output is not None and output.error is None
    assert "template_loaded" in llm.results["first"]
    assert "already_loaded" in llm.results["second"]
    transcript = json.dumps([message.get("content") for message in llm.messages])
    assert transcript.count("Count every synthetic exhibit.") == 1


@pytest.mark.asyncio
async def test_a_schema_outline_stays_whole_when_the_result_limit_is_small(monkeypatch):
    """A small window limits other results to 8,000 characters; half a schema is useless."""

    monkeypatch.setattr(
        "cognis.core.agent_loop._tool_result_ingestion_cap", lambda _ctx, _limit: 8_000
    )
    arguments = {"tool": "write_deliverable", "operation": "rich"}
    llm = _RawResultLLM([_call("outline", "describe_tool", arguments)])

    output = await _loop(llm).run_step(_context())

    assert output is not None and output.error is None
    described = json.loads(llm.results["outline"])
    assert described["descriptor"]["operation"]["operation"] == "rich"


@pytest.mark.parametrize("target", ["builtin:validate_tool_call", "validate_tool_call", {}])
def test_wrapped_preflight_replay_requires_successful_matching_result(target):
    arguments = {"action": "rich", "payload": {"title": "Replay", "blocks": []}}
    call = _call(
        "replay-validation",
        "call_tool",
        {
            "tool": target,
            "arguments": {"tool": "write_deliverable", "arguments": arguments},
        },
    )
    messages = [
        {"role": "assistant", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": call["id"],
            "content": json.dumps(
                {
                    "valid": True,
                    "schema_hash": "schema-hash",
                    "validation_state_fingerprint": "state-fingerprint",
                }
            ),
        },
    ]
    fingerprints = _replayed_write_deliverable_validation_fingerprints(messages)
    assert bool(fingerprints) == isinstance(target, str)
    messages[-1]["content"] = json.dumps({"valid": False})
    assert not _replayed_write_deliverable_validation_fingerprints(messages)
    assert not _replayed_write_deliverable_validation_receipts(messages)
