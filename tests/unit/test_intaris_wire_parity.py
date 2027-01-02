"""Rules-only fields reach Intaris only for an acknowledged rules session.

Strict, balanced, bounded_autonomy and legacy sessions must send the same
request bodies as before the rules profile existed: no preset, no Judge mode,
no executor isolation and no content trust.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from cognis.channels.target_refs import ChannelTargetRef, ChannelTargetRefCodec
from cognis.core.owner_recipients import OWNER_RECIPIENT
from cognis.core.policy_acknowledgements import (
    isolate_policy_acknowledgements,
    policy_acknowledgement,
)
from cognis.core.session import _intaris_session_policy
from cognis.core.tool_router import ToolRouter
from cognis.core.workflow_step_scope import canonical_digest
from cognis.models.agent import AgentCapabilities
from cognis.models.intaris_policy import EffectiveEvaluation
from cognis.models.tool import Permission, ToolCall
from cognis.providers.guardrails.intaris import IntarisProvider
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import ChannelContact, User
from cognis.tools.builtin.channels import SEND_CHANNEL_MESSAGE_TOOL
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.test_tool_router import _agent, _readonly_registry, _session

OTHER_PROFILES = ["legacy", "strict", "balanced", "bounded_autonomy"]


def _acknowledged(evaluation: str) -> dict:
    if evaluation == "legacy":
        return {"evaluation_policy_version": "legacy"}
    policy = {"evaluation_policy_version": "hybrid_v1", "profile": evaluation}
    if evaluation == "rules":
        policy |= {"preset": "cautious", "judge": {"mode": "off"}}
    return policy


@pytest_asyncio.fixture
async def wire() -> AsyncIterator[tuple[IntarisProvider, list[dict]]]:
    bodies: list[dict] = []

    signed: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/evaluate"
        body = json.loads(request.content)
        body["_authorization"] = request.headers["Authorization"]
        bodies.append(body)
        answer = {"decision": "approve", "call_id": f"e{len(bodies)}"}
        floor = body.get("minimum_outcome") or (body.get("context") or {}).get("minimum_outcome")
        if floor:
            # Intaris acknowledges a requested floor and applies it.
            answer |= {"decision": floor, "minimum_outcome": floor}
        return httpx.Response(200, json=answer)

    def sign_call_facts_jwt(subject: str, agent_id: str, **claims: str) -> str:
        signed.append({"sub": subject, "agent_id": agent_id, **claims})
        return f"call-facts-{len(signed)}"

    provider = IntarisProvider(
        "http://intaris.test",
        SimpleNamespace(
            sign_service_jwt=lambda *args, **kwargs: "signed-token",
            sign_call_facts_jwt=sign_call_facts_jwt,
        ),
    )
    provider.signed_call_facts = signed  # type: ignore[attr-defined]
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        base_url="http://intaris.test", transport=httpx.MockTransport(respond)
    )
    try:
        yield provider, bodies
    finally:
        await provider.client.aclose()


async def _evaluate_body(provider: IntarisProvider, bodies: list[dict]) -> dict:
    call = ToolCall(
        call_id="call-1",
        name="memory_search",
        arguments={"query": "notes"},
        runtime_metadata={
            "content_trust": "untrusted",
            "workspace_root": "/home/dev/app",
            "executor_environment": {
                "available": True,
                "executor_id": "exec-1",
                "home": "/home/dev",
                "isolation": "container",
            },
        },
    )
    router = ToolRouter(guardrails=provider, non_bypassable_patterns=[])
    await router.evaluate_tool_call(
        call, _agent({"*": Permission.EVALUATE}), _session(), _readonly_registry()
    )
    return bodies[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("evaluation", OTHER_PROFILES)
@isolate_policy_acknowledgements
async def test_other_profiles_send_no_rules_fields_to_evaluate(wire, evaluation: str) -> None:
    provider, bodies = wire
    policy = _acknowledged(evaluation)
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)

    body = await _evaluate_body(provider, bodies)

    context = body["context"]
    assert "content_trust" not in context
    assert context["executor_environment"] == {
        "available": True,
        "executor_id": "exec-1",
        "home": "/home/dev",
    }


@pytest.mark.asyncio
@isolate_policy_acknowledgements
async def test_an_unacknowledged_session_sends_no_rules_fields(wire) -> None:
    provider, bodies = wire

    context = (await _evaluate_body(provider, bodies))["context"]

    assert "content_trust" not in context
    assert "isolation" not in context["executor_environment"]


@pytest.mark.asyncio
@isolate_policy_acknowledgements
async def test_an_acknowledged_rules_session_sends_trust_and_isolation(wire) -> None:
    provider, bodies = wire
    policy = _acknowledged("rules")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)

    body = await _evaluate_body(provider, bodies)

    assert body["context"]["content_trust"] == "untrusted"
    # Isolation lowers scrutiny: only the signed controller facts carry it.
    assert "isolation" not in body["context"]["executor_environment"]
    assert body["controller_context"]["call_facts"]["isolation"] == "container"


@pytest.mark.asyncio
@isolate_policy_acknowledgements
async def test_rules_call_facts_place_the_call(wire) -> None:
    provider, bodies = wire
    policy = _acknowledged("rules")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    call = ToolCall(
        call_id="call-1",
        name="memory_search",
        arguments={"query": "notes"},
        runtime_metadata={
            "working_directory": "/home/dev/app/src",
            "executor_environment": {
                "executor_id": "exec-1",
                "cwd": "/home/dev/app",
                "home": "/home/dev",
                "isolation": "container",
            },
        },
    )
    router = ToolRouter(guardrails=provider, non_bypassable_patterns=[])
    await router.evaluate_tool_call(
        call,
        _agent({"*": Permission.EVALUATE}),
        _session(),
        _readonly_registry(),
        admission_attempt=1,
    )
    body = bodies[-1]
    facts = body["controller_context"]["call_facts"]
    assert {key: facts.get(key) for key in ("executor_id", "working_directory", "home")} == {
        "executor_id": "exec-1",
        "working_directory": "/home/dev/app/src",
        "home": "/home/dev",
    }
    # The admission identity is the request's, and it is signed.
    assert facts["logical_call_id"] == body["logical_call_id"] == "call-1.a1"
    (claims,) = provider.signed_call_facts  # type: ignore[attr-defined]
    assert claims["call_facts_digest"] == canonical_digest(facts)


@pytest.mark.asyncio
async def test_a_projected_document_write_signs_the_dispatched_arguments(wire) -> None:
    provider, bodies = wire
    arguments = {"title": "Report", "content": "x" * 80_000}
    context = {"tool": {"id": "builtin:artifact_write"}, "call_facts": {"isolation": "host"}}

    result = await provider.evaluate("session-a", "artifact_write", arguments, context)

    body = bodies[-1]
    facts = body["controller_context"]["call_facts"]
    assert body["args"]["content"]["truncated"] is True
    assert facts["args_digest"] == canonical_digest(body["args"])
    assert facts["dispatch_args_digest"] == canonical_digest(arguments)
    assert result.dispatch_args_digest == canonical_digest(arguments)


@pytest.mark.asyncio
@pytest.mark.parametrize("matches", [True, False])
async def test_the_router_dispatches_only_the_arguments_intaris_approved(matches: bool) -> None:
    from unittest.mock import AsyncMock, patch

    from cognis.models.tool import EvaluationResult, ToolResult
    from cognis.tools.builtin.artifact_tools import ARTIFACT_WRITE_TOOL
    from tests.unit.test_tool_router import _Executor, _Guardrails

    arguments = {"title": "Report", "content": "approved text"}
    approved = canonical_digest(arguments if matches else {**arguments, "content": "other"})
    guardrails = _Guardrails()
    guardrails.evaluate = AsyncMock(
        return_value=EvaluationResult(
            call_id="e-1", decision="approve", dispatch_args_digest=approved
        )
    )
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=ARTIFACT_WRITE_TOOL))
    call = ToolCall(
        call_id="call-1",
        name="artifact_write",
        arguments=arguments,
        runtime_metadata={"_program_caller": {"program_id": "p-1", "parent_call_id": "c-0"}},
    )
    written = ToolResult(output="written")
    with patch(
        "cognis.core.tool_router.handle_artifact_tool", AsyncMock(return_value=written)
    ) as write:
        result = await ToolRouter(guardrails=guardrails, non_bypassable_patterns=[]).execute(
            call, _session(), _agent({"*": Permission.EVALUATE}), registry, _Executor()
        )

    assert write.await_count == (1 if matches else 0)
    if not matches:
        assert result.metadata["code"] == "dispatch_arguments_changed"
        assert result.metadata["execution_state"] == "not_dispatched"


@pytest.mark.asyncio
async def test_a_chat_turn_dispatches_only_the_arguments_intaris_approved() -> None:
    """A chat-turn call whose approval names other arguments is refused, like a
    program's call."""
    from unittest.mock import AsyncMock

    from cognis.models.tool import EvaluationResult
    from tests.unit.test_tool_router import (
        _Executor,
        _Guardrails,
        _registry_with_result_limit,
        sanitize_mcp_tool_name,
    )

    registry = _registry_with_result_limit(600)
    arguments = {"path": "a.txt"}
    guardrails = _Guardrails()
    guardrails.evaluate = AsyncMock(
        return_value=EvaluationResult(
            call_id="e-1",
            decision="approve",
            dispatch_args_digest=canonical_digest({**arguments, "other": True}),
        )
    )
    executor = _Executor()
    result = await ToolRouter(guardrails=guardrails, non_bypassable_patterns=[]).execute(
        ToolCall(
            call_id="call-1",
            name=sanitize_mcp_tool_name("filesystem", "read_file"),
            arguments=arguments,
        ),
        _session(),
        _agent({"*": Permission.EVALUATE}),
        registry,
        executor,
    )

    assert executor.calls == 0
    assert result.metadata["code"] == "dispatch_arguments_changed"
    assert result.metadata["execution_state"] == "not_dispatched"


@pytest.mark.asyncio
@isolate_policy_acknowledgements
async def test_a_rules_agent_is_not_evaluated_before_its_session_is_acknowledged(wire) -> None:
    provider, bodies = wire
    agent = _agent({"*": Permission.EVALUATE})
    agent = agent.model_copy(
        update={
            "capabilities": agent.capabilities.model_copy(update={"intaris_evaluation": "rules"})
        }
    )
    call = ToolCall(call_id="call-1", name="memory_search", arguments={"query": "notes"})
    router = ToolRouter(guardrails=provider, non_bypassable_patterns=[])

    refused = await router.evaluate_tool_call(call, agent, _session(), _readonly_registry())
    assert (refused.decision, refused.conflict_code) == ("deny", "policy_unacknowledged")
    assert bodies == []

    policy = _acknowledged("rules")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    await router.evaluate_tool_call(call, agent, _session(), _readonly_registry())
    assert "call_facts" in bodies[-1]["controller_context"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("settings", "floor"),
    [({"guardrails_backend": "none"}, "escalate"), ({"guardrails_preset": "cautious"}, None)],
    ids=["weakens", "tightens"],
)
async def test_weakening_another_agent_asks_a_person_like_a_self_change(
    wire, contacts, settings: dict, floor: str | None
) -> None:
    from cognis.store.queries import create_agent
    from cognis.tools.builtin.agent_management import MANAGE_AGENTS_TOOL

    provider, bodies = wire
    async with contacts() as db:
        await create_agent(
            db,
            agent_id="helper",
            owner_email="user@example.com",
            name="Helper",
            status="active",
            capabilities={"guardrails_preset": "balanced"},
        )
        await db.commit()
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=MANAGE_AGENTS_TOOL))
    router = ToolRouter(guardrails=provider, non_bypassable_patterns=[], session_factory=contacts)
    call = ToolCall(
        call_id="call-1",
        name="manage_agents",
        arguments={"action": "settings_update", "agent_id": "helper", "settings": settings},
    )
    await router.evaluate_tool_call(call, _agent({"*": Permission.EVALUATE}), _session(), registry)
    assert bodies[-1]["context"].get("minimum_outcome") == floor


def _builtin(name: str):
    import importlib
    import pkgutil

    import cognis.tools.builtin as builtin
    from cognis.models.tool import ToolDefinition

    for module in pkgutil.iter_modules(builtin.__path__):
        for value in vars(importlib.import_module(f"cognis.tools.builtin.{module.name}")).values():
            if isinstance(value, ToolDefinition) and value.name == name:
                return value
    raise AssertionError(name)


_DECLARED = [
    ("manage_agents", {"action": "list"}, {"read_only": True, "effects": []}),
    *(
        ("cognis_setup", {"action": action}, {"read_only": True, "effects": []})
        for action in ("get", "doctor_report", "notices")
    ),
    ("cognis_setup", {"action": "doctor_run"}, {"read_only": False, "effects": ["write"]}),
    (
        "cognis_setup",
        {"action": "update", "change": "step", "step": "starters"},
        {"read_only": False, "effects": ["write"]},
    ),
    (
        "cognis_setup",
        {"action": "set_main_assistant", "agent_id": "helper"},
        {"read_only": False, "effects": ["write"]},
    ),
    (
        "manage_agents",
        {"action": "settings_update", "agent_id": "helper", "settings": {}},
        {"read_only": False, "effects": ["write"], "governance": "self_permission"},
    ),
    (
        "manage_schedules",
        {"action": "delete", "schedule_id": "s-1"},
        {"read_only": False, "effects": ["delete", "write"], "governance": "self_permission"},
    ),
    (
        "send_channel_message",
        {"target_ref": "t", "content": "hi", "idempotency_key": "k"},
        {"read_only": False, "effects": ["external_send", "write"]},
    ),
    (
        "artifact_delete",
        {"artifact_id": "art_1"},
        {"read_only": False, "effects": ["delete", "write"]},
    ),
    ("memory_delete", {"memory_id": "m-1"}, {"read_only": False, "effects": ["delete", "write"]}),
    (
        "write_deliverable",
        {"title": "T", "content": "x"},
        {"read_only": False, "effects": ["write"]},
    ),
    (
        "write_deliverable",
        {"title": "T", "content": "x", "allow_comments": True},
        {"read_only": False, "effects": ["external_send", "write"]},
    ),
    (
        "agent_conversation_send",
        {"conversation_id": "conv_1", "message": "Carry on."},
        {"read_only": False, "effects": ["external_agent", "write"]},
    ),
    (
        "create_task",
        {"workflow_id": "wf-1", "title": "Nightly"},
        {"read_only": False, "effects": ["external_agent", "write"]},
    ),
    ("memory_add", {"content": "Prefers tea."}, {"read_only": False, "effects": ["memory_write"]}),
    (
        "revoke_project_grant",
        {"project_id": "p-1", "grant_id": "g-1"},
        {"read_only": False, "effects": ["delete", "write"]},
    ),
    (
        "federation_blocks",
        {"action": "block", "target": "@mallory@example.org"},
        {"read_only": False, "governance": "self_permission"},
    ),
]


def _cognis_tools() -> dict[str, object]:
    """Every tool Cognis registers, by name: builtin modules, the static
    inventory and the orchestration tools of every mode."""
    import importlib
    import pkgutil

    import cognis.tools.builtin as builtin
    from cognis.api.runtime_support import static_tool_definitions
    from cognis.models.tool import ToolDefinition
    from cognis.tools.builtin.orchestration import OrchestrationMode, orchestration_tools

    found: dict[str, ToolDefinition] = {}
    for module in pkgutil.iter_modules(builtin.__path__):
        for value in vars(importlib.import_module(f"cognis.tools.builtin.{module.name}")).values():
            for item in value if isinstance(value, list | tuple) else [value]:
                if isinstance(item, ToolDefinition):
                    found.setdefault(item.name, item)
    for tool in static_tool_definitions(knowledgebase_enabled=True):
        found.setdefault(tool.name, tool)
    for mode in OrchestrationMode:
        for tool in orchestration_tools(mode):
            found.setdefault(tool.name, tool)
    return found


def test_every_cognis_tool_that_is_not_read_only_is_classified() -> None:
    """A new Cognis tool that writes must say what it does, or the rules
    review it like an unknown program; a classification names a real tool."""
    from cognis.tools.builtin.guardrail_effects import CLASSIFIED_TOOLS, GOVERNANCE_TOOLS

    tools = _cognis_tools()
    own = {
        name
        for name, tool in tools.items()
        if tool.source.type in {"builtin", "controller"}  # type: ignore[attr-defined]
    }
    writers = {name for name in own if not tools[name].read_only}  # type: ignore[attr-defined]
    assert sorted(writers - CLASSIFIED_TOOLS) == []
    assert sorted((CLASSIFIED_TOOLS | GOVERNANCE_TOOLS) - own) == []
    assert GOVERNANCE_TOOLS <= CLASSIFIED_TOOLS


@pytest.mark.asyncio
@isolate_policy_acknowledgements
@pytest.mark.parametrize(
    ("tool", "arguments", "declared"),
    _DECLARED,
    ids=[f"{t}-{i}" for i, (t, _, _) in enumerate(_DECLARED)],
)
async def test_cognis_declares_what_its_own_tools_do(
    wire, tool: str, arguments: dict, declared: dict
) -> None:
    provider, bodies = wire
    policy = _acknowledged("rules")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=_builtin(tool)))
    router = ToolRouter(guardrails=provider, non_bypassable_patterns=[])
    call = ToolCall(call_id="call-1", name=tool, arguments=arguments)
    await router.evaluate_tool_call(call, _agent({"*": Permission.EVALUATE}), _session(), registry)
    declaration = bodies[-1]["controller_context"]["call_facts"]["declaration"]
    assert {key: declaration.get(key) for key in declared} == declared
    assert (
        "governance" in declaration if "governance" in declared else "governance" not in declaration
    )


# Routes that ran before any evaluation: the handler that would run, and what
# Intaris must be told about the call.
_UNEVALUATED_ROUTES = [
    (
        "manage_schedules",
        {"action": "create", "name": "Nightly", "cron": "0 3 * * *", "workflow_id": "wf-1"},
        "handle_schedule_tool",
        {"read_only": False, "governance": "self_permission"},
    ),
    (
        "artifact_share",
        {"artifact_id": "art_1", "email": "friend@example.com", "permission": "view"},
        "handle_artifact_tool",
        {"read_only": False},
    ),
    (
        "memory_delete",
        {"memory_id": "m-1"},
        "handle_memory_tool",
        {"read_only": False, "effects": ["delete", "write"]},
    ),
    (
        "agent_conversation_send",
        {"conversation_id": "conv_1", "message": "Carry on."},
        "handle_delegate_tool_call",
        {"read_only": False},
    ),
]


@pytest.mark.asyncio
@isolate_policy_acknowledgements
@pytest.mark.parametrize(
    ("tool", "arguments", "handler", "declared"),
    _UNEVALUATED_ROUTES,
    ids=[tool for tool, _, _, _ in _UNEVALUATED_ROUTES],
)
@pytest.mark.parametrize("decision", ["deny", "escalate"])
async def test_a_rules_session_asks_intaris_before_any_cognis_tool_runs(
    wire, tool: str, arguments: dict, handler: str, declared: dict, decision: str
) -> None:
    """Under the rules profile every Cognis tool call that is not a read goes
    to Intaris first, whichever route runs it, even when the agent allows the
    tool; refused, nothing runs."""
    from unittest.mock import AsyncMock, patch

    provider, bodies = wire

    def refuse(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        return httpx.Response(200, json={"decision": decision, "call_id": "e1"})

    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        base_url="http://intaris.test", transport=httpx.MockTransport(refuse)
    )
    policy = _acknowledged("rules")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=_builtin(tool)))
    route_handler = AsyncMock(side_effect=AssertionError("the route ran"))
    with patch(f"cognis.core.tool_router.{handler}", route_handler):
        result = await ToolRouter(guardrails=provider, non_bypassable_patterns=[]).execute(
            ToolCall(call_id="call-1", name=tool, arguments=arguments),
            _session(),
            # The owner's allow rule does not replace the rules' decision.
            _agent({"*": Permission.ALLOW}),
            registry,
            None,
        )

    route_handler.assert_not_called()
    assert result.is_error
    assert result.metadata["evaluation"]["decision"] == decision
    (body,) = bodies
    assert (body["tool"], body["args"]) == (tool, arguments)
    declaration = body["controller_context"]["call_facts"]["declaration"]
    assert {key: declaration.get(key) for key in declared} == declared
    assert declaration["source"]["type"] == "builtin"


@pytest.mark.asyncio
@isolate_policy_acknowledgements
@pytest.mark.parametrize("evaluation", OTHER_PROFILES)
async def test_other_profiles_keep_their_routes(wire, evaluation: str) -> None:
    """Outside the rules profile a route that never asked Intaris still does not."""
    from unittest.mock import AsyncMock, patch

    from cognis.models.tool import ToolResult

    provider, bodies = wire
    policy = _acknowledged(evaluation)
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    tool, arguments, handler, _ = _UNEVALUATED_ROUTES[1]
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=_builtin(tool)))
    route_handler = AsyncMock(return_value=ToolResult(output="created"))
    with patch(f"cognis.core.tool_router.{handler}", route_handler):
        await ToolRouter(guardrails=provider, non_bypassable_patterns=[]).execute(
            ToolCall(call_id="call-1", name=tool, arguments=arguments),
            _session(),
            _agent({"*": Permission.EVALUATE}),
            registry,
            None,
        )

    assert bodies == []
    route_handler.assert_awaited_once()


def _rules_agent() -> SimpleNamespace:
    return SimpleNamespace(
        capabilities=AgentCapabilities(intaris_evaluation="rules", guardrails_preset="autonomous")
    )


@pytest.mark.parametrize("evaluation", ["strict", "balanced", "bounded_autonomy"])
@pytest.mark.parametrize("interaction_mode", [None, "none"])
def test_a_task_override_away_from_rules_drops_preset_and_judge_mode(
    evaluation: str, interaction_mode: str | None
) -> None:
    policy = _intaris_session_policy(
        "/tmp/work",
        agent=_rules_agent(),
        interaction_mode=interaction_mode,
        session_policy={"intaris_evaluation": evaluation},
    )
    assert policy["profile"] == evaluation
    assert "preset" not in policy
    assert "mode" not in policy.get("judge", {})


def test_a_task_override_to_rules_uses_the_agents_preset() -> None:
    agent = SimpleNamespace(
        capabilities=AgentCapabilities(intaris_evaluation="strict", guardrails_preset="cautious")
    )
    policy = _intaris_session_policy(
        "/tmp/work", agent=agent, session_policy={"intaris_evaluation": "rules"}
    )
    assert (policy["profile"], policy["preset"]) == ("rules", "cautious")


@pytest.mark.parametrize("evaluation", OTHER_PROFILES)
def test_a_child_of_another_profile_drops_its_agents_rules_settings(evaluation: str) -> None:
    policy = _intaris_session_policy(
        "/tmp/work",
        agent=_rules_agent(),
        inherited_evaluation=EffectiveEvaluation(evaluation, None, None),
    )
    assert policy.get("profile") == (None if evaluation == "legacy" else evaluation)
    assert "preset" not in policy
    assert "judge" not in policy
    assert "allow_recipients" not in policy


def test_a_rules_session_allows_replies_to_its_owner() -> None:
    policy = _intaris_session_policy("/tmp/work", agent=_rules_agent())
    assert policy["allow_recipients"] == ["cognis:owner"]


_CODEC = ChannelTargetRefCodec("wire-test-secret")


def _person(email: str) -> dict[str, str]:
    return {"channel_type": "web", "address": email, "address_kind": "cognis_user_email"}


def _target(chat_id: str, *, sender_id: str | None = None, chat_kind: str = "direct") -> str:
    return _CODEC.encode(
        ChannelTargetRef(
            kind="target",
            user_email="user@example.com",
            account_id="acct-1",
            channel_type="signal",
            chat_id=chat_id,
            chat_kind=chat_kind,  # type: ignore[arg-type]
            sender_id=sender_id,
        )
    )


@pytest_asyncio.fixture
async def contacts(tmp_path):
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    factory = create_session_factory(engine)
    from cognis.bootstrap import run_schema_bootstrap

    await run_schema_bootstrap(engine)
    async with factory() as db:
        for email in ("user@example.com", "other@example.com"):
            db.add(User(email=email, name=email, password_hash="x", role="user"))
        await db.flush()
        db.add_all(
            [
                ChannelContact(
                    contact_id="c-owner",
                    channel_type="signal",
                    sender_id="+15550100",
                    user_email="user@example.com",
                    verified=True,
                ),
                ChannelContact(
                    contact_id="c-unverified",
                    channel_type="signal",
                    sender_id="+15550101",
                    user_email="user@example.com",
                    verified=False,
                ),
                ChannelContact(
                    contact_id="c-other",
                    channel_type="signal",
                    sender_id="+15550102",
                    user_email="other@example.com",
                    verified=True,
                ),
            ]
        )
        await db.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def _send_context(wire, contacts, evaluation: str, arguments: dict) -> dict:
    provider, bodies = wire
    policy = _acknowledged(evaluation)
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=SEND_CHANNEL_MESSAGE_TOOL))
    router = ToolRouter(
        guardrails=provider,
        non_bypassable_patterns=[],
        session_factory=contacts,
        channel_target_refs=_CODEC,
    )
    call = ToolCall(
        call_id="call-1",
        name="send_channel_message",
        arguments={"content": "hello", "idempotency_key": "k1", **arguments},
    )
    await router.evaluate_tool_call(call, _agent({"*": Permission.EVALUATE}), _session(), registry)
    return bodies[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "recipients"),
    [
        ({"target_ref": _target("+15550100")}, [OWNER_RECIPIENT]),
        # The send goes to the chat, not to whoever last wrote in it.
        ({"target_ref": _target("chat-9", sender_id="+15550100")}, ["chat-9"]),
        ({"target_ref": _target("+15550100", sender_id="+15550102")}, [OWNER_RECIPIENT]),
        ({"target_ref": _target("+15550101")}, ["+15550101"]),
        ({"target_ref": _target("+15550102")}, ["+15550102"]),
        ({"target_ref": _target("group-1", sender_id="+15550100", chat_kind="group")}, None),
        ({"target_ref": "forged"}, None),
        ({"recipient": _person("user@example.com")}, [OWNER_RECIPIENT]),
        ({"recipient": _person("other@example.com")}, ["other@example.com"]),
        (
            {"recipient": {"channel_type": "signal", "address": "+15550100"}},
            [OWNER_RECIPIENT],
        ),
        # Normalized the way the send normalizes it.
        (
            {"recipient": {"channel_type": "Signal", "address": " +15550100 "}},
            [OWNER_RECIPIENT],
        ),
        ({"recipient": _person("USER@example.com")}, [OWNER_RECIPIENT]),
        # A recipient the send would refuse is not resolved.
        ({"recipient": {"channel_type": "web", "address": "user@example.com"}}, None),
        ({"recipient": {"channel_type": "signal", "address": "not a number"}}, None),
        ({"recipient": {"channel_type": "signal", "address": "+15550100", "x": 1}}, None),
    ],
)
@isolate_policy_acknowledgements
async def test_a_rules_session_names_where_a_channel_send_goes(
    wire, contacts, arguments: dict, recipients: list[str] | None
) -> None:
    body = await _send_context(wire, contacts, "rules", arguments)
    # Only the controller context carries them, bound to this exact call by
    # a controller token; the ordinary context never does.
    assert "recipients" not in body["context"]
    assert "call_facts" not in body["context"]
    facts = body["controller_context"]["call_facts"]
    assert facts.get("recipients") == recipients
    assert facts["tool"] == "send_channel_message"
    assert facts["args_digest"] == canonical_digest(body["args"])
    assert facts["declaration"]["source"]["type"] == "builtin"
    (claims,) = wire[0].signed_call_facts
    assert body["_authorization"] == "Bearer call-facts-1"
    assert claims["session_id"] == body["session_id"]
    assert claims["call_facts_digest"] == canonical_digest(facts)


@pytest.mark.asyncio
@pytest.mark.parametrize("evaluation", OTHER_PROFILES)
@isolate_policy_acknowledgements
async def test_other_profiles_send_no_recipients(wire, contacts, evaluation: str) -> None:
    body = await _send_context(wire, contacts, evaluation, {"target_ref": _target("+15550100")})
    assert "recipients" not in body["context"]
    assert "controller_context" not in body
    assert body["_authorization"] == "Bearer signed-token"


_AGENT_CHANGES = [
    ("bindings_set", {"secondary_agent_ids": ["agent-a"]}, "escalate"),
    (
        "hook_assignments_put",
        {"assignment": {"hook_id": "system:working-reminder", "enabled": True}},
        "escalate",
    ),
    ("knowledgebases_add", {"knowledgebase_ids": ["kb-1"]}, "escalate"),
    ("share_create", {"grantee_email": "other@example.com"}, "escalate"),
    ("access_key_issue", {"name": "Trip planner"}, "escalate"),
    ("federation_update", {"returns_documents": True}, "escalate"),
    ("activate", {}, "escalate"),
    ("update", {"status": "active"}, "escalate"),
    # Describing text cannot widen what an agent may do.
    ("update", {"description": "Reviews pull requests"}, None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "change", "floor"),
    _AGENT_CHANGES,
    ids=[f"{action}-{index}" for index, (action, _, _) in enumerate(_AGENT_CHANGES)],
)
@isolate_policy_acknowledgements
async def test_an_agents_change_to_another_agent_waits_for_a_person(
    wire, contacts, action: str, change: dict, floor: str | None
) -> None:
    """Through the router, in a session the rules do not decide: only what
    cannot widen an agent reaches it without a person."""
    from unittest.mock import AsyncMock, patch

    from cognis.models.tool import ToolResult
    from cognis.store.queries import create_agent
    from cognis.tools.builtin.agent_management import MANAGE_AGENTS_TOOL

    provider, bodies = wire
    policy = _acknowledged("balanced")
    with policy_acknowledgement("session-a", {"policy": policy}) as acknowledgement:
        acknowledgement.acknowledge(policy)
    async with contacts() as db:
        await create_agent(
            db, agent_id="helper", owner_email="user@example.com", name="Helper", status="active"
        )
        await db.commit()
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=MANAGE_AGENTS_TOOL))
    agent = _agent({"*": Permission.EVALUATE}).model_copy(
        update={"tools": {"opt_in_builtin_tools": ["manage_agents"]}}
    )
    managed = AsyncMock(return_value=ToolResult(output="updated"))
    with patch("cognis.core.tool_router.handle_agent_management_tool", managed):
        result = await ToolRouter(
            guardrails=provider, non_bypassable_patterns=[], session_factory=contacts
        ).execute(
            ToolCall(
                call_id="call-1",
                name="manage_agents",
                arguments={"action": action, "agent_id": "helper", **change},
            ),
            _session(),
            agent,
            registry,
            None,
        )

    (body,) = bodies
    assert body.get("minimum_outcome") == floor
    assert managed.await_count == (0 if floor else 1), result.output
