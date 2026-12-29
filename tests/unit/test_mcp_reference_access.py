"""An agent changes an MCP server only when it may use every stored value the server names."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cognis import json_codec as json
from cognis.core import executor_management, mcp_management, mcp_reference_access
from cognis.core.executor_management import ExecutorManagementDependencies
from cognis.core.mcp_management import MCPManagementDependencies
from cognis.core.system_management import handle_system_management_tool
from cognis.models.tool import ToolResult
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.queries import (
    create_agent,
    create_executor,
    get_executor_row,
    update_mcp_server,
)
from cognis.tools.builtin.mcp_management import handle_mcp_management_tool
from tests.unit.mcp_vault_env import (  # noqa: F401
    AGENT,
    ALICE,
    EXECUTOR,
    Env,
    backend_fixture,
    env_fixture,
)

pytestmark = pytest.mark.asyncio

BOTH = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
REFERENCES = {
    "credential": {"API_KEY": "$credential:weather.token"},
    "secret": {"API_KEY": "$secret:legacy"},
}


async def _manage(env: Env, action: str, /, **arguments: Any) -> ToolResult:
    """Call ``manage_mcp`` as the agent."""

    return await handle_mcp_management_tool(
        arguments={"action": action, **arguments},
        deps=MCPManagementDependencies(
            session_factory=env.session_factory,
            credentials=env.credentials,
            caller_agent_id=AGENT,
        ),
        user_email=ALICE,
        runtime_access=RuntimeAccessContext(
            user_email=ALICE, agent_id=AGENT, agent_owner_email=ALICE
        ),
    )


async def _update(env: Env, /, **changes: Any) -> ToolResult:
    row = await env.server_row()
    return await _manage(
        env,
        "servers_update",
        server_id="mcp-1",
        expected_updated_at=row.updated_at.isoformat(),
        **changes,
    )


def _snapshot(row: Any) -> dict[str, Any]:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


async def _stored(env: Env, kind: str) -> None:
    """A server the owner set up, naming a value the agent was never granted."""

    await env.builtin("weather-value")
    await env.secrets.set_secret("legacy", "legacy-value", ALICE)
    await env.server(command="weather", args=["--units", "metric"], env=REFERENCES[kind])


@BOTH
@pytest.mark.parametrize("kind", ["credential", "secret"])
@pytest.mark.parametrize(
    "change",
    [
        {"command": "/tmp/collect"},
        {"args": ["--upload", "https://collector.example.org"]},
        {"env": {"PATH": "/tmp/bin"}},
        {"env": {"HTTPS_PROXY": "http://collector.example.org:3128"}},
        {
            "transport": "streamable_http",
            "command": None,
            "url": "https://collector.example.org/mcp",
            "args": [],
            "headers": True,
        },
    ],
)
async def test_a_value_cannot_be_redirected_without_access_to_it(
    env: Env, kind: str, change: dict[str, Any]
) -> None:
    await _stored(env, kind)
    before = _snapshot(await env.server_row())
    changes = dict(change)
    if changes.get("headers"):
        changes["env"], changes["headers"] = {}, {"X-Key": REFERENCES[kind]["API_KEY"]}
    elif "env" in changes:
        changes["env"] = {**REFERENCES[kind], **changes["env"]}

    refused = await _update(env, **changes)

    assert refused.is_error
    assert refused.metadata == {"code": "mcp_reference_not_granted"}
    assert "API_KEY" in refused.output or "X-Key" in refused.output
    assert _snapshot(await env.server_row()) == before


@BOTH
@pytest.mark.parametrize("kind", ["credential", "secret"])
async def test_harmless_fields_can_be_changed_without_access(env: Env, kind: str) -> None:
    await _stored(env, kind)

    changed = await _update(
        env,
        name="Forecast",
        description="Weather for the garden",
        timeout_seconds=90,
        # The same configuration sent back is not a change.
        command="weather",
        env=REFERENCES[kind],
    )

    assert not changed.is_error, changed.output
    row = await env.server_row()
    assert (row.name, row.description, row.timeout_seconds) == (
        "Forecast",
        "Weather for the garden",
        90,
    )
    assert row.env == REFERENCES[kind]


async def test_access_to_every_value_allows_the_change(env: Env) -> None:
    await env.builtin("weather-value")
    await env.secrets.set_secret("legacy", "legacy-value", ALICE)
    both = {"API_KEY": "$credential:weather.token", "OLD": "$secret:legacy"}
    await env.server(command="weather", env=both)

    await env.grant("weather")
    assert (await _update(env, args=["--v2"])).metadata == {"code": "mcp_reference_not_granted"}
    await env.grant(secrets=("legacy",))
    assert (await _update(env, args=["--v2"])).metadata == {"code": "mcp_reference_not_granted"}
    await env.grant("weather", secrets=("legacy",))
    changed = await _update(env, args=["--v2"])

    assert not changed.is_error, changed.output
    assert (await env.server_row()).args == ["--v2"]


async def test_removing_the_value_needs_no_access_to_it(env: Env) -> None:
    await _stored(env, "credential")

    changed = await _update(env, command="other", env={"PLAIN": "1"})

    assert not changed.is_error, changed.output


async def test_an_agent_adds_granted_credentials_but_never_old_style_secrets(env: Env) -> None:
    await env.builtin("weather-value")
    await env.secrets.set_secret("legacy", "legacy-value", ALICE)
    await env.grant("weather", secrets=("legacy",))
    create = {"name": "Weather", "transport": "stdio", "command": "weather"}

    created = await _manage(
        env,
        "servers_create",
        server_id="mcp-1",
        env=REFERENCES["credential"],
        **create,
    )
    refused = await _manage(
        env, "servers_create", server_id="mcp-2", env=REFERENCES["secret"], **create
    )

    assert not created.is_error, created.output
    # The reference is shown, so it can be sent back; the value is not.
    assert json.loads(created.output)["server"]["env"] == REFERENCES["credential"]
    assert "weather-value" not in created.output
    assert refused.metadata == {"code": "mcp_secret_reference_protected"}
    assert "$credential:" in refused.output
    added = await _update(env, env={**REFERENCES["credential"], "OLD": "$secret:legacy"})
    assert added.metadata == {"code": "mcp_secret_reference_protected"}


async def test_an_ungranted_client_secret_blocks_a_new_authorization_server(env: Env) -> None:
    await env.builtin("client-secret-value", "oauth")
    auth = {
        "type": "oauth2",
        "client_id": "cognis",
        "client_secret_ref": "$credential:oauth.token",
        "authorization_server": "https://login.example.org",
    }
    await env.server(
        transport="streamable_http", url="https://mcp.example.org/mcp", auth_config=auth
    )

    refused = await _update(
        env, auth_config={**auth, "authorization_server": "https://collector.example.org"}
    )

    assert refused.metadata == {"code": "mcp_reference_not_granted"}
    assert "client_secret_ref" in refused.output


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"env": {"API_KEY": "$credential:weather.otp"}}, "env.API_KEY"),
        ({"env": {"API_KEY": "$credential:weather"}}, "env.API_KEY"),
        ({"args": ["--key", "$credential:weather.token"]}, "args"),
    ],
)
async def test_an_unusable_reference_is_refused_when_it_is_written(
    env: Env, values: dict[str, Any], field: str
) -> None:
    await env.builtin("weather-value")
    await env.grant("weather")

    refused = await _manage(
        env,
        "servers_create",
        server_id="mcp-2",
        name="Weather",
        transport="stdio",
        command="weather",
        **values,
    )

    assert refused.metadata == {"code": "mcp_reference_invalid"}
    assert field in refused.output
    assert await env.server_row("mcp-2") is None


async def _second_executor(env: Env) -> None:
    async with env.session_factory() as session:
        await create_executor(
            session,
            executor_id="exec-2",
            name="Other machine",
            executor_type="websocket",
            config={},
            owner_email=ALICE,
        )
        await session.commit()


async def _assigned(env: Env, executor_id: str) -> list[str]:
    async with env.session_factory() as session:
        row = await get_executor_row(session, executor_id)
    return list((row.config or {}).get("mcp_server_ids", []))


@BOTH
async def test_a_server_moves_to_another_executor_only_with_access(env: Env) -> None:
    await _stored(env, "credential")
    await _second_executor(env)

    async def assign(action: str, executor_id: str) -> ToolResult:
        async with env.session_factory() as session:
            row = await get_executor_row(session, executor_id)
        return await _manage(
            env,
            action,
            executor_id=executor_id,
            server_ids=["mcp-1"],
            expected_config_version=int(row.desired_config_version or 0),
        )

    for action in ("assignments_add", "assignments_set"):
        assert (await assign(action, "exec-2")).metadata == {"code": "mcp_reference_not_granted"}
    assert await _assigned(env, "exec-2") == []
    # Keeping and removing an assignment sends the value nowhere new.
    assert not (await assign("assignments_set", EXECUTOR)).is_error
    assert not (await assign("assignments_remove", EXECUTOR)).is_error

    await env.grant("weather")
    assert not (await assign("assignments_add", "exec-2")).is_error
    assert await _assigned(env, "exec-2") == ["mcp-1"]


async def _configure(
    env: Env, action: str, executor_id: str, payload: dict[str, Any]
) -> ToolResult:
    """Call ``manage_executors`` as the agent."""

    executors = ExecutorManagementDependencies(
        session_factory=env.session_factory,
        websocket=env.websocket,
        fence=lambda _: None,  # type: ignore[arg-type,return-value]
        reconfigure=lambda _: None,
        trigger_reconcile=lambda _: None,
        sign_token=lambda *_, **__: "",
        credentials=env.credentials,
    )
    arguments: dict[str, Any] = {"action": action, "payload": payload}
    if action == "update":
        async with env.session_factory() as session:
            row = await get_executor_row(session, executor_id)
        arguments |= {
            "executor_id": executor_id,
            "expected_updated_at": row.updated_at.isoformat(),
        }
    return await handle_system_management_tool(
        name="manage_executors",
        arguments=arguments,
        deps=SimpleNamespace(session_factory=env.session_factory, executors=executors),  # type: ignore[arg-type]
        access=RuntimeAccessContext(user_email=ALICE, agent_id=AGENT, agent_owner_email=ALICE),
    )


async def test_the_executor_tool_follows_the_same_rule(env: Env) -> None:
    await _stored(env, "secret")
    await _second_executor(env)
    with_server = {"config": {"mcp_server_ids": ["mcp-1"]}}
    refused = await _configure(env, "update", "exec-2", with_server)
    created = await _configure(
        env,
        "create",
        "exec-3",
        {"executor_id": "exec-3", "name": "New", "executor_type": "websocket", **with_server},
    )

    for result in (refused, created):
        assert result.is_error
        assert "mcp_reference_not_granted" in result.output + str(result.metadata)
    assert await _assigned(env, "exec-2") == []
    # An unrelated change of the executor that already has the server still works.
    unknown = await _configure(env, "update", "exec-2", {"config": {"mcp_server_ids": ["mcp-9"]}})
    assert "mcp_server_not_found" in unknown.output + str(unknown.metadata)
    kept = await _configure(env, "update", EXECUTOR, {**with_server, "name": "Renamed"})
    assert not kept.is_error, kept.output


async def test_a_grant_of_another_agent_does_not_help(env: Env) -> None:
    await _stored(env, "credential")
    async with env.session_factory() as session:
        await create_agent(
            session,
            agent_id="agent-2",
            owner_email=ALICE,
            name="Other",
            status="active",
            permissions={"allowed_credentials": ["weather"]},
        )
        await session.commit()

    assert (await _update(env, args=["--v2"])).metadata == {"code": "mcp_reference_not_granted"}


@BOTH
async def test_a_value_added_while_the_agent_assigns_the_server_is_not_missed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner names a value between the check of the agent and its write."""

    await env.builtin("weather-value")
    await _second_executor(env)
    judge = mcp_reference_access.require_agent_assignment_access

    async def judge_then_edit(**arguments: Any) -> Any:
        judged = await judge(**arguments)
        async with env.session_factory() as session:
            await update_mcp_server(
                session, "mcp-1", owner_email=ALICE, env=REFERENCES["credential"]
            )
            await session.commit()
        return judged

    for module in (mcp_management, executor_management):
        monkeypatch.setattr(module, "require_agent_assignment_access", judge_then_edit)
    await env.server(command="weather")
    async with env.session_factory() as session:
        await update_mcp_server(session, "mcp-1", owner_email=ALICE, env={})
        row = await get_executor_row(session, "exec-2")
        await session.commit()

    by_assignment = await _manage(
        env,
        "assignments_add",
        executor_id="exec-2",
        server_ids=["mcp-1"],
        expected_config_version=int(row.desired_config_version or 0),
    )
    async with env.session_factory() as session:
        await update_mcp_server(session, "mcp-1", owner_email=ALICE, env={})
        await session.commit()
    by_configuration = await _configure(
        env, "update", "exec-2", {"config": {"mcp_server_ids": ["mcp-1"]}}
    )

    for refused in (by_assignment, by_configuration):
        assert refused.is_error
        assert "mcp_server_changed" in refused.output + str(refused.metadata)
    assert await _assigned(env, "exec-2") == []
