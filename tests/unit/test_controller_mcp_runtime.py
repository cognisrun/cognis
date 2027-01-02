"""Controller-hosted MCP tools pass the same inventory filters on every runtime path.

The production runtime factory builds the step runtime for an in-process executor, a
remote (WebSocket) executor and a preview (``prepare_only``); the owner's hosted tools
come from ``controller_mcp.inventory_tools``, replaced here by two fixed definitions.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.api import runtime_support
from cognis.core import controller_mcp
from cognis.core.executor_policy import ExecutorPolicy
from cognis.mcp_runtime import mcp_tools_to_definitions
from cognis.models.agent import AgentDefinition
from cognis.providers.executor.in_process import InProcessExecutorProvider
from cognis.providers.memory.backends import MemoryBackends
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import ExecutorRow
from cognis.tools.registry import ToolRegistry
from cognis.tools.skills import ResolvedSkillSet
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_runtime_support import (
    _MissingWebSocketProvider,
    _ReadyWebSocketProvider,
    _SecretsProvider,
    _shared_in_process_connection,
)

HOSTED = ["mcp_tasks__add_task", "mcp_tasks__list_tasks"]


def _hosted_tools() -> list[Any]:
    tools = mcp_tools_to_definitions(
        "tasks",
        [
            {"name": "list_tasks", "inputSchema": {"type": "object"}},
            {"name": "add_task", "inputSchema": {"type": "object"}},
        ],
        30,
        server_id="mcp_tasks",
    )
    return [
        tool.model_copy(update={"source": tool.source.model_copy(update={"host": "controller"})})
        for tool in tools
    ]


async def _runtime(
    env: Any, monkeypatch: pytest.MonkeyPatch, path: str, tools: dict[str, Any], surface: str | None
) -> Any:
    executor_type = "websocket" if path == "remote" else "in_process"

    async def policy(*_: object, **__: object) -> ExecutorPolicy:
        return ExecutorPolicy(allow_in_process=True, allow_subprocess=False)

    async def executor_config(*_: object, **__: object) -> dict[str, object]:
        return {
            "executor_id": "owner_local",
            "executor_type": executor_type,
            "enabled_tools": [],
            "enabled_tool_groups": [],
            "config": {},
            "executor_owner_email": OWNER,
            "owner_email": OWNER,
            "selection_source": "explicit",
            "runtime_state": "active",
            "desired_config_version": 1,
            "applied_config_version": 1,
        }

    async def web_config(*_: object, **__: object) -> dict[str, object]:
        return {"web_available_backends": [], "web_backend": None}

    async def skills(*_: object, **__: object) -> ResolvedSkillSet:
        return ResolvedSkillSet()

    async def inventory(*_: object, **__: object) -> list[Any]:
        return _hosted_tools()

    monkeypatch.setattr(runtime_support, "load_executor_policy", policy)
    monkeypatch.setattr(runtime_support, "_resolve_eligible_executor_config", executor_config)
    monkeypatch.setattr(runtime_support, "_resolve_web_config", web_config)
    monkeypatch.setattr(runtime_support, "resolve_skills_for_agent", skills)
    monkeypatch.setattr(controller_mcp, "inventory_tools", inventory)
    if path == "remote":
        executor: Any = SimpleNamespace(
            websocket=_ReadyWebSocketProvider("owner_local"), status_provider=None
        )
    else:
        executor = InProcessExecutorProvider(env.factory)
        executor.websocket = _MissingWebSocketProvider()
    factory = runtime_support.build_step_runtime_factory(
        providers=SimpleNamespace(
            _session_factory=env.factory,
            executor=executor,
            secrets=_SecretsProvider(),
            memory=MemoryBackends({}),
        ),
        shared_registry=ToolRegistry(),
        shared_connection=_shared_in_process_connection(),
        session_factory=env.factory,
        artifact_store=env.store,
    )
    definition = AgentDefinition.model_validate(
        {
            "agent_id": ATLAS,
            "owner_email": OWNER,
            "name": ATLAS,
            "execution": {"executor_id": "owner_local"},
            "tools": tools,
        }
    )
    access = RuntimeAccessContext(
        user_email=OWNER, agent_id=ATLAS, agent_owner_email=OWNER, control_surface=surface
    )
    return await factory(
        agent=definition,
        user_email=OWNER,
        access_context=access,
        prepare_only=path == "preview",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["in_process", "remote", "preview"])
@pytest.mark.parametrize(
    ("tools", "surface", "expected"),
    [
        ({}, None, HOSTED),
        ({"disabled_tools": ["mcp_tasks__add_task"]}, None, ["mcp_tasks__list_tasks"]),
        ({"disabled_mcp_servers": ["local_mcp:mcp_tasks"]}, None, []),
        # A task-control chat sees only its exact read allowlist.
        ({}, "task_control", []),
    ],
)
async def test_hosted_tools_follow_the_agents_inventory_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    tools: dict[str, Any],
    surface: str | None,
    expected: list[str],
) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        async with env.factory() as db:
            db.add(
                ExecutorRow(
                    executor_id="owner_local",
                    name="Local",
                    owner_email=OWNER,
                    executor_type="websocket" if path == "remote" else "in_process",
                    status="active",
                    config={},
                )
            )
            await db.commit()
        runtime = await _runtime(env, monkeypatch, path, tools, surface)
        try:
            names = sorted(
                tool.name
                for tool in runtime.tool_registry.list_tools()
                if tool.name.startswith("mcp_tasks__")
            )
        finally:
            await runtime.cleanup()
    assert names == expected
