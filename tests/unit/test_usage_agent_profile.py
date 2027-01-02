"""Usage records the agent profile that each model request ran on."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.core.detached_inference import detached_summary_request
from cognis.models.agent import AgentRuntimeProfile
from cognis.providers.llm.usage_attribution import controller_request
from cognis.providers.llm.usage_capture import UsageCapture
from cognis.providers.llm.usage_scope import current_usage_execution
from cognis.providers.memory.backends import MemoryBackends
from tests.unit.test_agent_loop import (
    CHAT_POLICY,
    AgentDefinition,
    AgentLoop,
    PauseWaiter,
    SessionLock,
    StepContext,
    StepDefinition,
    ToolRegistry,
    _FakeContextAssembler,
    _NoopEventBus,
    _NoopGuardrails,
    _NoopRememberQueue,
    _NoopSessionCache,
    _NoopSessionManager,
    _SessionStub,
    _test_model_info,
)


def _recorded_profile(actor: str, kwargs: dict[str, Any]) -> str | None:
    """The agent profile the usage capture records for one request with these options."""
    request = controller_request(
        UsageCapture(
            sink=SimpleNamespace(try_emit=lambda _: True),
            controller_owner_id="controller-usage",
            coverage_epoch_id="epoch-usage",
        ),
        actor=actor,
        purpose="default",
        model=None,
        kwargs={key: value for key, value in kwargs.items() if key.startswith("cognis_")},
    )
    resources = request.attribution.resources
    return resources.agent_profile_id if resources is not None else None


def _agent() -> AgentDefinition:
    return AgentDefinition(
        agent_id="agent-1",
        owner_email="user@example.com",
        name="Agent",
        agent_profiles={
            name: AgentRuntimeProfile(
                profile_id=name,
                description=f"The {name} profile.",
                model="test-model",
                agent_switchable=True,
            )
            for name in ("developer", "senior")
        },
        default_agent_profile_id="developer",
    )


def _loop(llm: Any, assembler: Any = None) -> AgentLoop:
    return AgentLoop(
        providers=SimpleNamespace(memory=MemoryBackends({}), llm=llm, guardrails=_NoopGuardrails()),
        session_manager=_NoopSessionManager(),
        session_cache=_NoopSessionCache(),
        context_assembler=assembler or _FakeContextAssembler(),
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )


class _LLM:
    def __init__(self, answers: list[list[dict[str, Any]]] | None = None) -> None:
        self.answers = list(answers or [])
        self.profiles: list[str | None] = []

    async def get_model_info(self, model: str | None, **_: Any) -> Any:
        return _test_model_info()

    async def resolve_model_target(self, *, explicit_model: str | None, **_: Any) -> Any:
        return explicit_model or "test-model", "test-provider"

    def count_tokens(self, text: str, model: str | None = None) -> int:
        return len(text)

    async def stream_generate(self, messages: Any, **kwargs: Any) -> Any:
        self.profiles.append(_recorded_profile(kwargs["acting_user_email"], kwargs))
        for chunk in self.answers.pop(0) if self.answers else [_say("done")]:
            yield chunk

    async def generate(self, messages: Any, **kwargs: Any) -> dict[str, Any]:
        self.profiles.append(_recorded_profile(kwargs["acting_user_email"], kwargs))
        return {"choices": [{"message": {"role": "assistant", "content": "Summary."}}]}


def _say(text: str) -> dict[str, Any]:
    return {"choices": [{"delta": {"content": text}}]}


def _switch(profile_id: str) -> list[dict[str, Any]]:
    arguments = json.dumps({"profile_id": profile_id, "reason": "The rest is harder."})
    call = {"index": 0, "id": "call-switch", "function": {"name": "switch_agent_profile"}}
    call["function"]["arguments"] = arguments
    return [
        {"choices": [{"delta": {"tool_calls": [call]}}]},
        {"choices": [{"finish_reason": "tool_calls", "delta": {}}]},
    ]


def _conversation() -> SimpleNamespace:
    return SimpleNamespace(
        conversation_id="conv-1",
        agent_id="agent-1",
        agent_profile_id="developer",
        title=None,
        title_source="unset",
    )


def _session() -> _SessionStub:
    return _SessionStub(
        session_id="sess-1",
        intaris_session_id="sess-1",
        mnemory_session_id=None,
        user_email="user@example.com",
        agent_id="agent-1",
        agent_profile_id="developer",
        parent_session_id=None,
        conversation_id="conv-1",
    )


@pytest.mark.asyncio
async def test_turn_requests_record_the_profile_they_ran_on(monkeypatch) -> None:
    async def persist_switch(**kwargs: Any) -> None:
        kwargs["session"].agent_profile_id = kwargs["profile_id"]
        kwargs["conversation"].agent_profile_id = kwargs["profile_id"]

    monkeypatch.setattr(
        "cognis.core.profile_switching.persist_agent_profile_switch", persist_switch
    )
    llm = _LLM([_switch("senior")])
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_session(),
        conversation=_conversation(),
        agent=_agent(),
        policy=CHAT_POLICY,
        user_message="Start simple, then switch.",
        user_attachments=[],
        system_initiated=False,
        tool_registry=ToolRegistry(),
        turn_id="turn-1",
    )

    output = await _loop(llm).run_step(ctx)

    assert output is not None and output.content == "done"
    assert llm.profiles == ["developer", "senior"]
    assert current_usage_execution.get() is None


@pytest.mark.asyncio
async def test_detached_summary_records_the_conversation_profile() -> None:
    llm = _LLM()
    assembler = _FakeContextAssembler(max_context_tokens=100_000)

    async def assemble_snapshot(**kwargs: Any) -> Any:
        return await assembler.assemble(user_message=kwargs["instruction"])

    assembler.assemble_snapshot = assemble_snapshot
    loop = _loop(llm, assembler)
    session = _session()
    conversation = _conversation()
    conversation.agent_profile_id = "senior"
    session.agent_profile_id = None
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=session,
        conversation=conversation,
        agent=_agent(),
        todos=[],
        policy=CHAT_POLICY,
        user_message="",
        system_initiated=True,
        tool_registry=None,
    )

    request = await detached_summary_request(
        providers=SimpleNamespace(llm=llm),
        prepare=lambda: loop.prepare_handoff_inference(ctx, None, "Summarize this."),
        session=session,
    )()

    assert await request.summarize() == "Summary."
    assert llm.profiles == ["senior"]
    assert current_usage_execution.get() is None
