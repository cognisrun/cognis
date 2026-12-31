"""Values of MCP servers from Cognis or a vault: who gets which value, and what is never sent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from cognis.core.mcp_credentials import authorize_mcp_dispatch
from cognis.core.mcp_values import runtime_value_issues
from cognis.mcp_runtime import MCPClientError, build_mcp_client
from cognis.models.credential import CredentialAccessError
from cognis.models.tool import MCPServerConfig
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.models import ExecutorRow, User
from cognis.value_refs import InvalidValueReferenceError, parse_value_reference
from tests.unit.mcp_vault_env import (  # noqa: F401
    AGENT,
    ALICE,
    BOB,
    EXECUTOR,
    Env,
    backend_fixture,
    env_fixture,
    http_clients_fixture,
)

pytestmark = pytest.mark.asyncio

HTTP = {"transport": "streamable_http", "url": "https://mcp.example.org/mcp"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain text", None),
        ("Bearer $secret:api-key", None),
        ("$secret:api-key", ("secret", "api-key", None, "")),
        ("$credential:mail.password", ("credential", "mail", "password", "")),
        ("Bearer $credential:mail.token", ("credential", "mail", "token", "Bearer ")),
        ("$credential:mail.fields.API key.v2", ("credential", "mail", "fields.API key.v2", "")),
    ],
)
async def test_the_grammar_tells_references_from_literals(value: str, expected: Any) -> None:
    found = parse_value_reference(value)

    if expected is None:
        assert found is None
    else:
        assert found is not None
        assert (found.kind, found.name, found.field, found.prefix) == expected


@pytest.mark.parametrize(
    "value",
    [
        "$credential:",
        "$credential:mail",
        "$credential:mail.",
        "$credential: mail.password",
        "$credential:mail.otp",
        "$credential:a.token$credential:b.token",
    ],
)
async def test_a_malformed_reference_is_an_error_and_never_a_literal(value: str) -> None:
    with pytest.raises(InvalidValueReferenceError):
        parse_value_reference(value)


async def test_env_values_come_from_cognis_and_from_the_vault_under_one_grammar(env: Env) -> None:
    await env.link(env.vault_item(), "vault-item")
    await env.builtin("built-in-token", "own")
    await env.secrets.set_secret("legacy", "legacy-value", ALICE)
    await env.server(
        command="weather",
        env={
            "VAULT": "$credential:vault-item.password",
            "OWN": "key=$credential:own.token",
            "OLD": "$secret:legacy",
            "PLAIN": "42",
        },
    )

    runtime = await env.resolve()

    [server] = runtime.servers
    client = build_mcp_client(server, runtime.secrets)
    assert client.env == {
        "VAULT": "first-key",
        "OWN": "key=built-in-token",
        "OLD": "legacy-value",
        "PLAIN": "42",
    }
    # An executor of any version understands this configuration, and it holds no value.
    assert server.env["OLD"] == "$secret:legacy"
    assert all("$credential:" not in value for value in server.env.values())
    for hidden in ("first-key", "built-in-token", "legacy-value"):
        assert hidden not in server.model_dump_json()
        assert hidden not in str(runtime.metadata)
        assert hidden not in repr(runtime)


async def test_nothing_else_on_the_executor_can_ask_for_a_credential_by_name(env: Env) -> None:
    await env.builtin("value")
    await env.server(command="weather", env={"API_KEY": "$credential:weather.token"})

    first, second = (await env.resolve()).secrets, (await env.resolve()).secrets

    # The name is new with every delivery, so neither a skill nor another server can know it.
    assert list(first.values()) == list(second.values()) == ["value"]
    assert not set(first) & set(second)
    assert not [name for name in first if "weather" in name or "mcp-1" in name]


async def test_a_value_that_a_server_repeats_in_its_tools_is_not_published(env: Env) -> None:
    await env.builtin("synthetic-key-value")
    await env.server(**env.probe(API_KEY="$credential:weather.token", PROBE_ECHO="1"))

    executor = await env.connect()

    row = await env.executor_row()
    [tool] = [tool for tool in row.observed_tools if tool["name"].endswith("__key")]
    assert "[REDACTED]" in tool["description"]
    assert "synthetic-key-value" not in str(row.observed_tools)
    assert (await executor.call("key")).output == "key=synthetic-key-value"


async def test_a_header_can_have_text_in_front_of_the_stored_value(env: Env) -> None:
    await env.link(env.vault_item(), "vault-item")
    await env.server(
        **HTTP,
        headers={"Authorization": "Bearer $credential:vault-item.password"},
        auth_config={"type": "static_headers"},
    )

    runtime = await env.resolve()

    client = build_mcp_client(runtime.servers[0], runtime.secrets)
    assert client.headers["Authorization"] == "Bearer first-key"


async def _revoke(env: Env) -> None:
    await env.builtin("value")
    await env.credentials.revoke_credential("weather", ALICE)


async def _expire(env: Env) -> None:
    await env.builtin("value", expires_at=datetime.now(UTC) - timedelta(minutes=1))


async def _agent_scoped(env: Env) -> None:
    await env.builtin("value", scope="agent", agent_id=AGENT)


async def _somebody_elses(env: Env) -> None:
    await env.builtin("bobs-value", user_email=BOB)


async def _deleted_in_the_vault(env: Env) -> None:
    await env.link(env.vault_item())
    env.vault.ciphers.clear()
    env.vault.revision += 1
    env.clock[0] += 31


async def _empty(env: Env) -> None:
    await env.builtin("")


async def _nothing(_: Env) -> None:
    return None


async def _unreachable(env: Env) -> None:
    await env.link(env.vault_item())
    env.vault.online = False


async def _sign_in_refused(env: Env) -> None:
    await env.link(env.vault_item())
    env.vault.token_status = 400


async def _disabled_connection(env: Env) -> None:
    from sqlalchemy import update

    from cognis.store.models import CredentialStoreConnectionRow

    await env.link(env.vault_item())
    async with env.session_factory() as session:
        await session.execute(update(CredentialStoreConnectionRow).values(enabled=False))
        await session.commit()


@pytest.mark.parametrize(
    ("prepare", "field", "code", "retryable"),
    [
        (_nothing, "token", "value_not_found", False),
        (_somebody_elses, "token", "value_not_found", False),
        (_revoke, "token", "value_inactive", False),
        (_expire, "token", "value_expired", False),
        (_agent_scoped, "token", "value_agent_scoped", False),
        (_empty, "token", "value_empty", False),
        (_deleted_in_the_vault, "password", "value_item_missing", False),
        (_disabled_connection, "password", "value_vault_disconnected", False),
        (_unreachable, "password", "value_vault_unavailable", True),
        (_sign_in_refused, "password", "value_vault_login_failed", True),
    ],
)
async def test_a_server_without_its_value_is_not_started_and_says_why(
    env: Env, prepare: Any, field: str, code: str, retryable: bool
) -> None:
    await prepare(env)
    await env.builtin("other-value", "other")
    await env.server(
        command="weather",
        env={"API_KEY": f"$credential:weather.{field}", "OTHER": "$credential:other.token"},
    )

    runtime = await env.resolve()

    assert runtime.servers == []
    # Not even the value that could be read leaves the controller.
    assert runtime.secrets == {}
    [status] = runtime.metadata["mcp_servers"]
    assert (status["status"], status["error_class"], status["retryable"]) == (
        "failed",
        code,
        retryable,
    )
    [issue] = runtime_value_issues(runtime.metadata, "mcp-1")
    assert (issue["field"], issue["code"]) == ("env.API_KEY", code)
    assert "weather" in issue["message"].lower()
    assert "bobs-value" not in str(runtime.metadata)


async def test_a_missing_field_is_named(env: Env) -> None:
    await env.link(env.vault_item())
    await env.server(command="weather", env={"API_KEY": "$credential:weather.fields.key"})

    [issue] = runtime_value_issues((await env.resolve()).metadata, "mcp-1")

    assert issue["code"] == "value_field_missing"
    assert "credential weather (fields.key)" in issue["message"]


async def test_a_header_value_that_would_split_the_request_is_refused(env: Env) -> None:
    await env.builtin("abc\r\nX-Injected: yes")
    await env.server(**HTTP, headers={"X-Key": "$credential:weather.token"})

    [issue] = runtime_value_issues((await env.resolve()).metadata, "mcp-1")

    assert issue["code"] == "value_invalid"
    assert "X-Injected" not in issue["message"]


async def test_a_shared_server_never_reads_a_personal_credential(env: Env) -> None:
    await env.builtin("personal-value")
    await env.server(
        command="weather",
        env={"API_KEY": "$credential:weather.token"},
        owner_email=SYSTEM_USER_EMAIL,
        shared=True,
    )

    runtime = await env.resolve()

    assert runtime.servers == []
    assert runtime.secrets == {}
    [issue] = runtime_value_issues(runtime.metadata, "mcp-1")
    assert issue["code"] == "mcp_reference_shared_server"


async def _make_alice(env: Env, role: str) -> None:
    async with env.session_factory() as session:
        await session.execute(update(User).where(User.email == ALICE).values(role=role))
        await session.commit()


@pytest.mark.parametrize("role", ["user", "admin"])
async def test_a_personal_server_never_reads_a_system_secret(env: Env, role: str) -> None:
    await env.secrets.set_secret("shared-key", "system-value", SYSTEM_USER_EMAIL, scope="system")
    await _make_alice(env, role)
    await env.server(command="weather", env={"API_KEY": "$secret:shared-key"})

    runtime = await env.resolve()

    assert runtime.servers == []
    assert runtime.secrets == {}
    [issue] = runtime_value_issues(runtime.metadata, "mcp-1")
    assert issue["code"] == "value_system_secret"
    assert "shared-key" in issue["message"]
    assert "Store your own secret" in issue["message"]
    assert "system-value" not in str(runtime.metadata)

    await env.secrets.set_secret("shared-key", "own-value", ALICE)
    runtime = await env.resolve()
    [server] = runtime.servers
    assert build_mcp_client(server, runtime.secrets).env == {"API_KEY": "own-value"}


async def _give_executor_to_instance(env: Env) -> None:
    async with env.session_factory() as session:
        await session.execute(
            update(ExecutorRow)
            .where(ExecutorRow.executor_id == EXECUTOR)
            .values(owner_email=SYSTEM_USER_EMAIL)
        )
        await session.commit()


async def test_a_shared_server_sends_a_system_secret_only_to_an_executor_of_the_instance(
    env: Env,
) -> None:
    await env.secrets.set_secret("shared-key", "system-value", SYSTEM_USER_EMAIL, scope="system")
    await env.server(
        command="weather",
        env={"API_KEY": "$secret:shared-key"},
        owner_email=SYSTEM_USER_EMAIL,
        shared=True,
    )

    # Alice owns the executor and could read everything in its configuration.
    runtime = await env.resolve()

    assert runtime.servers == []
    assert runtime.secrets == {}
    [issue] = runtime_value_issues(runtime.metadata, "mcp-1")
    assert issue["code"] == "mcp_system_secret_personal_executor"
    assert "shared-key" in issue["message"]
    assert "system-value" not in str(runtime.metadata)

    await env.secrets.set_secret("shared-key", "own-value", ALICE)
    runtime = await env.resolve()
    [server] = runtime.servers
    assert build_mcp_client(server, runtime.secrets).env == {"API_KEY": "own-value"}

    await _give_executor_to_instance(env)
    runtime = await env.resolve()
    [server] = runtime.servers
    assert build_mcp_client(server, runtime.secrets).env == {"API_KEY": "system-value"}


async def test_an_executor_refuses_a_value_the_controller_did_not_resolve() -> None:
    for value in ("$secret:missing", "$credential:weather.token"):
        with pytest.raises(MCPClientError) as caught:
            build_mcp_client(
                MCPServerConfig(name="Weather", command="weather", env={"API_KEY": value}), {}
            )
        assert "API_KEY" in str(caught.value)


async def _dispatch(env: Env, agent_id: str = AGENT) -> Any:
    return await authorize_mcp_dispatch(
        session_factory=env.session_factory,
        credentials=env.credentials,
        executor_id=EXECUTOR,
        server_id="mcp-1",
        agent_id=agent_id,
    )


async def test_credential_bearer_runs_with_a_vault_item_under_the_agents_grant(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.grant("weather")
    await env.server(
        **HTTP,
        auth_config={
            "type": "credential_bearer",
            "credential_ref": "$credential:weather.password",
            "credential_agent_id": AGENT,
        },
    )
    executor = await env.connect()

    assert [client.headers["Authorization"] for client in http_clients] == ["Bearer first-key"]
    # A call is bound to what the executor runs with, and asks the vault nothing.
    calls = env.vault.api_calls
    revision = await _dispatch(env)
    assert revision == executor.runner._mcp_credential_revisions["mcp-1"]
    assert env.vault.api_calls == calls
    assert await env.viewed() == [item_id]

    env.rotate(item_id, "second-key")
    await env.watcher().check_executor(EXECUTOR)

    assert http_clients[-1].headers["Authorization"] == "Bearer second-key"
    assert http_clients[0].closed
    assert await _dispatch(env) != revision

    await env.grant()
    with pytest.raises(CredentialAccessError):
        await _dispatch(env)
