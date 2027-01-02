"""The controller mirrors an executor's inference-only mode and refuses tool work on it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException

from cognis.api.executor_ws import handle_executor_websocket
from cognis.api.models import ExecutorUpdateRequest
from cognis.core.agent_management import AgentManagementDependencies
from cognis.core.executor_management import list_executors_route, update_executor_route
from cognis.core.executor_policy import ExecutorPolicy
from cognis.core.executor_pool import ExecutorAvailability, resolve_executor_pool
from cognis.core.harness_executors import harness_host_refusal
from cognis.core.management_access import ManagementActor
from cognis.models.tool import ExecutorHandle, ToolCall
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.executor.delivery import DeliveryState, ExecutorDeliveryError
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.runtime_context import RuntimeAccessContext
from cognis.store import queries
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base
from cognis.tools.builtin.agent_management import handle_agent_management_tool
from tests.unit.harness_env import (
    EXECUTOR,
    Controller,
    ScriptedExecutor,
    add_executor,
    executor_row,
)

ALICE = "alice@example.com"


@pytest_asyncio.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[Any]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield create_session_factory(engine)
    await engine.dispose()


@pytest_asyncio.fixture
async def controller(session_factory: Any) -> AsyncIterator[Controller]:
    running = Controller(session_factory, "controller-a")
    yield running
    await running.close()


async def _connect(
    session_factory: Any, controller: Controller, executor_mode: str | None
) -> ScriptedExecutor:
    # The record asks for tools, as the production records of such executors could.
    await add_executor(
        session_factory,
        enabled_tools=["bash", "web_fetch"],
        enabled_tool_groups=["web", "browser"],
        labels={"role": "inference"},
    )
    return await controller.connect(ScriptedExecutor(executor_mode=executor_mode))


def _configure_params(executor: ScriptedExecutor) -> dict[str, Any]:
    return next(params for method, params in executor.calls if method == "executor.configure")


async def _run_tool(controller: Controller) -> Any:
    connection = controller.websocket.get_ready_connection(EXECUTOR)
    return await connection.tool_execute(
        ToolCall(call_id="call-1", name="bash", arguments={"command": "id"})
    )


@pytest.mark.asyncio
async def test_an_announced_executor_gets_no_tools_and_refuses_tool_calls(
    session_factory: Any, controller: Controller
) -> None:
    executor = await _connect(session_factory, controller, "inference")

    params = _configure_params(executor)
    assert params["enabled_tools"] == []
    assert params["enabled_tool_groups"] == []
    assert params["mcp_servers"] == []
    assert params["skill_manifests"] == []
    assert params["secrets"] == {}
    assert params["web_config"] == {}
    assert params["config"]["browser"] == {"enabled": False}

    row = await executor_row(session_factory)
    assert row.runtime_metadata["capabilities"]["inference_only"] is True
    assert row.runtime_metadata["capabilities"]["channels"] is False
    shown = await list_executors_route(
        SimpleNamespace(session_factory=session_factory),
        ManagementActor(SYSTEM_USER_EMAIL, "admin"),
    )
    assert [(item.executor_id, item.inference_only) for item in shown] == [(EXECUTOR, True)]

    result = await _run_tool(controller)
    assert result.is_error is True
    assert result.metadata["code"] == "executor_inference_only"
    assert "COGNIS_EXECUTOR_MODE=inference" in result.output
    assert executor.count("tool.execute") == 0

    # It still hosts harness sessions.
    assert harness_host_refusal(row, provider_owner=ALICE) is None
    router = InferenceRouter(controller.websocket, session_factory=session_factory)
    targets = await router.harness_targets(
        HarnessKind.CLAUDE_CODE,
        executor_id=None,
        executor_labels={"role": "inference"},
        provider_owner=ALICE,
    )
    assert [handle.executor_id for _, handle in targets] == [EXECUTOR]


@pytest.mark.parametrize("executor_mode", [None, "standard"])
@pytest.mark.asyncio
async def test_an_executor_that_does_not_announce_it_keeps_its_tools(
    session_factory: Any, controller: Controller, executor_mode: str | None
) -> None:
    executor = await _connect(session_factory, controller, executor_mode)

    assert _configure_params(executor)["enabled_tools"] == ["bash", "web_fetch"]
    row = await executor_row(session_factory)
    assert row.runtime_metadata["capabilities"]["inference_only"] is False
    await _run_tool(controller)
    assert executor.count("tool.execute") == 1


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (
            "executor.mcp.reload_credentials",
            {"server_id": "srv", "secrets": {"TOKEN": "synthetic-secret"}},
        ),
        ("channel.start", {"account_id": "a", "credentials": {"token": "synthetic"}}),
    ],
)
@pytest.mark.asyncio
async def test_nothing_but_inference_is_sent_to_it(
    session_factory: Any, controller: Controller, method: str, params: dict[str, Any]
) -> None:
    """Whichever path built a request, the connection to it does not send it."""

    executor = await _connect(session_factory, controller, "inference")
    connection = controller.websocket.get_ready_connection(EXECUTOR)

    with pytest.raises(ExecutorDeliveryError) as refused:
        await connection.rpc_call(method, params, timeout=5)

    assert refused.value.code == "executor_inference_only"
    assert refused.value.delivery_state is DeliveryState.NOT_SENT
    assert executor.count(method) == 0


@pytest.mark.asyncio
async def test_status_reads_of_all_executors_skip_it(
    session_factory: Any, controller: Controller
) -> None:
    """Background shell and language server reads run for every connected executor."""

    executor = await _connect(session_factory, controller, "inference")
    connection = controller.websocket.get_ready_connection(EXECUTOR)
    row = await executor_row(session_factory)
    row.runtime_metadata = {**row.runtime_metadata, "configure_capabilities": ["lsp_status_v1"]}
    handle = ExecutorHandle(
        executor_id=EXECUTOR,
        executor_type="websocket",
        metadata={"runtime_metadata": row.runtime_metadata},
    )

    assert await connection.background_shell_status(include_completed=True) == {"shells": []}
    report = await controller.websocket.get_lsp_status(handle)

    assert report.state == "unsupported"
    assert executor.count("shell.background_status") == 0
    assert executor.count("lsp.status") == 0


class _FailingConfigure(ScriptedExecutor):
    async def _answer(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        if method != "executor.configure":
            await super()._answer(request_id, method, params)
            return
        self._frames.put_nowait(
            {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": "boom"}}
        )
        self.configured.set()


@pytest.mark.asyncio
async def test_the_mode_is_recorded_even_when_configure_fails(
    session_factory: Any, controller: Controller
) -> None:
    """A standard executor that comes back in inference mode is shown so at once."""

    await add_executor(session_factory, enabled_tools=["bash"])
    executor = _FailingConfigure(executor_mode="inference")
    executor.app = controller.app  # type: ignore[attr-defined]
    # It never becomes ready, so it is connected without waiting for that.
    controller.sockets.append(
        asyncio.create_task(
            handle_executor_websocket(
                executor,  # type: ignore[arg-type]
                controller.websocket,
                controller.providers,
                session_factory,
            )
        )
    )
    # The ready metadata is stored before configure is sent.
    await asyncio.wait_for(executor.configured.wait(), 5)

    row = await executor_row(session_factory)
    assert row.runtime_metadata["capabilities"]["inference_only"] is True
    with pytest.raises(HTTPException):
        await update_executor_route(
            SimpleNamespace(session_factory=session_factory),  # type: ignore[arg-type]
            ManagementActor(SYSTEM_USER_EMAIL, "admin"),
            EXECUTOR,
            ExecutorUpdateRequest(enabled_tools=["bash", "read"]),
        )


@pytest.mark.asyncio
async def test_tools_and_mcp_servers_cannot_be_enabled_on_it(
    session_factory: Any, controller: Controller
) -> None:
    await _connect(session_factory, controller, "inference")
    deps = SimpleNamespace(session_factory=session_factory)
    actor = ManagementActor(SYSTEM_USER_EMAIL, "admin")

    for body in (
        ExecutorUpdateRequest(enabled_tools=["bash"]),
        ExecutorUpdateRequest(enabled_tool_groups=["browser"]),
        ExecutorUpdateRequest(config={"mcp_server_ids": ["srv"]}),
    ):
        with pytest.raises(HTTPException) as refused:
            await update_executor_route(deps, actor, EXECUTOR, body)  # type: ignore[arg-type]
        assert refused.value.status_code == 400
        assert "serves inference only" in str(refused.value.detail)
    row = await executor_row(session_factory)
    assert row.enabled_tools == ["bash", "web_fetch"]


# ---------------------------------------------------------------- agents and rules


@pytest_asyncio.fixture
async def agent_store(session_factory: Any) -> Any:
    async with session_factory() as session:
        await queries.create_user(session, ALICE, ALICE, "!", role="user")
        for executor_id, labels, inference_only in (
            ("exec-tools", {"role": "work", "place": "lab"}, False),
            ("exec-llm", {"role": "inference", "place": "lab"}, True),
        ):
            row = await queries.create_executor(
                session,
                executor_id=executor_id,
                name=executor_id,
                executor_type="websocket",
                owner_email=ALICE,
                labels=labels,
                config={},
            )
            row.runtime_metadata = {"capabilities": {"inference_only": inference_only}}
        await queries.create_agent(
            session,
            agent_id="gardener",
            name="Gardener",
            owner_email=ALICE,
            status="active",
            execution={"executor_id": "exec-tools"},
        )
        await session.commit()
    return session_factory


async def _settings_update(factory: Any, settings: dict[str, Any]) -> dict[str, Any]:
    result = await handle_agent_management_tool(
        tool_name="manage_agents",
        deps=AgentManagementDependencies(session_factory=factory),
        user_email=ALICE,
        current_agent_id="manager",
        runtime_access=RuntimeAccessContext(
            user_email=ALICE, agent_id="manager", agent_owner_email=ALICE, agent_type="primary"
        ),
        arguments={"action": "settings_update", "agent_id": "gardener", "settings": settings},
        self_mutation_approved=True,  # a person approved the change
    )
    return {"error": result.output} if result.is_error else json.loads(result.output)


@pytest.mark.parametrize(
    "settings",
    [
        {"executor_id": "exec-llm"},
        {"executor_selector": {"role": "inference"}},
        {
            "executor_rules": [
                {
                    "when": {"audience": ["shared"]},
                    "executor_id": "exec-tools",
                    "additional_executors": [{"executor_id": "exec-llm"}],
                }
            ]
        },
        {"executor_rules": [{"when": {"audience": ["shared"]}, "executor_id": "exec-llm"}]},
    ],
)
@pytest.mark.asyncio
async def test_an_agent_cannot_be_bound_to_it(agent_store: Any, settings: dict[str, Any]) -> None:
    answer = await _settings_update(agent_store, settings)
    assert "serve" in answer.get("error", "") and "inference only" in answer["error"]
    async with agent_store() as session:
        assert (await queries.get_agent(session, "gardener")).execution == {
            "executor_id": "exec-tools"
        }


@pytest.mark.asyncio
async def test_a_selector_that_also_matches_tool_executors_never_picks_it(
    agent_store: Any,
) -> None:
    answer = await _settings_update(agent_store, {"executor_selector": {"place": "lab"}})
    assert "error" not in answer, answer

    pool = await resolve_executor_pool(
        session_factory=agent_store,
        agent_execution={"executor_selector": {"place": "lab"}},
        user_email=ALICE,
        executor_owner_email=ALICE,
        policy=ExecutorPolicy(),
    )
    states = {target.executor_id: target.state for target in pool.primary}
    assert states["exec-llm"] == ExecutorAvailability.INFERENCE_ONLY
    assert all(not target.usable for target in pool.primary if target.executor_id == "exec-llm")
