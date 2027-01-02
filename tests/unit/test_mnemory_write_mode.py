"""How a Mnemory agent's memories are stored when no memory model is configured.

Mnemory extracts facts with the model of the mnemory_extraction route. With
``write=auto`` (what new agents get) and no such model, a turn stores explicit
memories as written and does not remember turns on its own. An agent without
the option extracts as before, since Mnemory may have its own model.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from cognis.core.agent_profiles import resolve_agent_profile
from cognis.core.tool_router import ToolRouter
from cognis.models.agent import AgentCapabilities, AgentDefinition
from cognis.models.config import ModelInfo
from cognis.models.tool import ToolCall
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.backends.memory.mnemory import settle_write_mode
from cognis.providers.llm.routing import INHERIT_COMPANION_MODEL
from cognis.providers.memory.backends import MemoryBackends
from cognis.providers.memory.policy import resolve_memory_policy
from cognis.runtime_context import scoped_runtime_context
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, LLMProvider, ModelRouting, User
from tests.unit.test_memory_subject import OWNER, Mnemory, _agent, _session
from tests.unit.test_memory_subject import mnemory as mnemory  # noqa: F401 - fixture
from tests.unit.test_tool_router import _Guardrails as _RouterGuardrails
from tests.unit.test_tool_router import _readonly_registry


class _LLM:
    """The model service: configured references resolve, and the generic resolver
    always finds the default chat model (as it does on a configured instance)."""

    async def resolve_model_target(self, *args, **kwargs):
        return "default-chat-model", "companion-provider"

    async def resolve_model_reference(self, reference, **kwargs):
        provider_id, _, model = reference.partition("/")
        return model, provider_id

    async def get_model_info(self, model, **kwargs):
        return ModelInfo(model_id=model, model_mode="chat")


@asynccontextmanager
async def _routing(tmp_path: Path, routes: dict[str, str], *, provider_status: str = "active"):
    """A controller database with global ``routes`` (role -> model)."""
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/routing.db")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        async with factory() as session:
            session.add(User(email=SYSTEM_USER_EMAIL))
            await session.flush()
            session.add(
                LLMProvider(
                    provider_id="companion-provider",
                    display_name="Companion",
                    location="controller",
                    backend="litellm",
                    owner_email=SYSTEM_USER_EMAIL,
                    # Admission serves only a model the provider offers.
                    config={"models": [{"model_id": "extract-model"}, {"model_id": "lite-model"}]},
                    status=provider_status,
                )
            )
            await session.flush()
            for role, model in routes.items():
                session.add(
                    ModelRouting(
                        owner_email=SYSTEM_USER_EMAIL,
                        task_type=role,
                        model=model,
                        provider_id=None
                        if model == INHERIT_COMPANION_MODEL
                        else "companion-provider",
                    )
                )
            await session.commit()
        yield factory
    finally:
        await engine.dispose()


def _policy(options: dict[str, object]):
    agent = AgentDefinition(
        agent_id="agent-1",
        owner_email=OWNER,
        name="Agent",
        capabilities=AgentCapabilities(memory_backend="mnemory", memory_backend_options=options),
    )
    return resolve_memory_policy(agent, resolve_agent_profile(agent), frozenset({"mnemory"}))


AUTO = {"write": "auto"}
LITE = {"companion_lite": "lite-model"}
INHERITS = {**LITE, "mnemory_extraction": INHERIT_COMPANION_MODEL}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "routes", "status", "write", "auto_remember"),
    [
        # No memory model: Mnemory's own requests would find none, even though
        # the generic resolver would fall back to the default chat model.
        (AUTO, {}, "active", "verbatim", False),
        (AUTO, {"mnemory_extraction": "extract-model"}, "active", "extract", True),
        # The route inherits its companion default.
        (AUTO, LITE, "active", "extract", True),
        (AUTO, INHERITS, "active", "extract", True),
        # The model's provider is switched off.
        (AUTO, LITE, "disabled", "verbatim", False),
        ({"write": "verbatim"}, LITE, "active", "verbatim", False),
        ({"write": "extract"}, {}, "active", "extract", True),
        ({"mode": "proactive", **AUTO}, LITE, "active", "extract", False),
        # Agents from before the option keep extracting without a Cognis route:
        # Mnemory may use a model of its own.
        ({}, {}, "active", "extract", True),
        ({"mode": "proactive"}, {}, "active", "extract", False),
    ],
)
async def test_the_turn_writes_verbatim_without_a_memory_model(
    tmp_path, options, routes, status, write, auto_remember
):
    async with _routing(tmp_path, routes, provider_status=status) as factory:
        policy = await settle_write_mode(_policy(options), _LLM(), factory)
    assert (policy.write_mode, policy.auto_remember) == (write, auto_remember)
    assert policy.audit_metadata()["memory_write"] == write


def test_agents_without_the_option_keep_their_options_and_policy():
    assert _policy({}).policy_fingerprint == _policy({"mode": "full_auto"}).policy_fingerprint
    assert _policy({}).policy_fingerprint != _policy({"write": "verbatim"}).policy_fingerprint
    with pytest.raises(ValueError, match="Mnemory write must be one of"):
        _policy({"write": "summarize"})


async def _call(mnemory: Mnemory, name: str, arguments: dict, write: str):
    router = ToolRouter(
        guardrails=_RouterGuardrails(), memory=MemoryBackends({"mnemory": mnemory.provider})
    )
    call = ToolCall(
        call_id="call-1",
        name=name,
        arguments=arguments,
        runtime_metadata={"memory_policy_enabled": True, "memory_write": write},
    )
    with scoped_runtime_context(user_email=OWNER, agent_id="agent-1", agent_owner_email=OWNER):
        return await router.execute(call, _session(), _agent(), _readonly_registry(), object())


@pytest.mark.asyncio
async def test_verbatim_turns_store_the_memories_as_written(mnemory: Mnemory):
    await _call(mnemory, "memory_add", {"content": "Prefers tea", "infer": True}, "verbatim")
    batch = {"memories": [{"content": "Lives in Brno"}, {"content": "Has a dog", "infer": True}]}
    await _call(mnemory, "memory_add_batch", batch, "verbatim")
    writes = [
        body
        for (path, _, _), body in zip(mnemory.requests, mnemory.bodies, strict=True)
        if path.startswith("/api/memories")
    ]
    assert writes[0]["infer"] is False
    assert [item["infer"] for item in writes[1]["memories"]] == [False, False]
    # The caller's arguments are not changed.
    assert batch["memories"][1]["infer"] is True


@pytest.mark.asyncio
async def test_extracting_turns_leave_the_choice_to_the_agent(mnemory: Mnemory):
    await _call(mnemory, "memory_add", {"content": "Prefers tea", "infer": True}, "extract")
    assert mnemory.bodies[0]["infer"] is True


@pytest.mark.asyncio
async def test_verbatim_turns_refuse_the_agents_own_memories(mnemory: Mnemory):
    result = await _call(
        mnemory,
        "memory_add_batch",
        {
            "memories": [
                {"content": "Fact", "role": "user"},
                {"content": "Lesson", "role": "assistant"},
            ]
        },
        "verbatim",
    )
    assert result.is_error
    assert "memory_verbatim_assistant" in result.output, result.output
    assert mnemory.requests == []
