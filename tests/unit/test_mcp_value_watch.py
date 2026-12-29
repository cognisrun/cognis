"""A changed stored value reaches a running MCP server by itself, and nothing else happens."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from cognis.api.executor_runtime import reload_mcp_server_credentials
from cognis.core.mcp_values import runtime_value_issues
from cognis.models.credential import CredentialAccessError, SourceConfirmation
from cognis.providers.executor.delivery import DeliveryState, ExecutorDeliveryError
from cognis.store.models import ExecutorRow, MCPServerRow
from tests.unit.mcp_vault_env import (  # noqa: F401
    ALICE,
    EXECUTOR,
    Env,
    backend_fixture,
    env_fixture,
    http_clients_fixture,
)

pytestmark = pytest.mark.asyncio

BOTH = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


async def _running(env: Env, **connect: Any) -> tuple[str, Any]:
    """The probe server running with the password of a vault item."""

    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**env.probe(API_KEY="$credential:weather.password"))
    executor = await env.connect(**connect)
    assert (await executor.call("key")).output == "key=first-key"
    return item_id, executor


@BOTH
async def test_a_rotated_vault_item_restarts_a_stdio_server_that_cannot_run_twice(env: Env) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "second-key")

    await env.watcher().check_executor(EXECUTOR)

    assert (await executor.call("key")).output == "key=second-key"
    # The old process was gone before the new one took its port and lock.
    assert env.probe_log() == ["start:first-key", "stop:first-key", "start:second-key"]
    assert runtime_value_issues(await env.metadata(), "mcp-1") == []
    assert (await env.executor_row()).runtime_state == "active"


async def test_checks_are_silent_and_the_vault_hears_of_every_handover_once(env: Env) -> None:
    item_id, executor = await _running(env)
    assert await env.viewed() == [item_id]
    watcher = env.watcher()
    syncs = env.vault.sync_calls

    for _ in range(5):
        env.clock[0] += 60
        requests = env.vault.api_calls
        await watcher.check_executor(EXECUTOR)
        # One question whether the vault changed, no download and no "item viewed".
        assert env.vault.api_calls - requests <= 1

    assert env.vault.sync_calls == syncs
    assert await env.viewed() == [item_id]
    assert executor.methods == ["executor.configure"]

    env.rotate(item_id, "second-key")
    await watcher.check_executor(EXECUTOR)
    await watcher.check_executor(EXECUTOR)

    assert executor.methods == ["executor.configure", "executor.mcp.replace_server"]
    assert await env.viewed() == [item_id, item_id]


async def test_changes_inside_cognis_are_applied_too(env: Env) -> None:
    await env.secrets.set_secret("legacy", "old", ALICE)
    await env.builtin("old", "own")
    await env.server(**env.probe(API_KEY="$secret:legacy", SECOND="$credential:own.token"))
    executor = await env.connect()
    watcher = env.watcher()

    await env.secrets.set_secret("legacy", "new", ALICE)
    await watcher.check_executor(EXECUTOR)
    assert (await executor.call("key")).output == "key=new"

    await env.builtin("new", "own")
    await watcher.check_executor(EXECUTOR)
    assert env.probe_log() == ["start:old", "stop:old", "start:new", "stop:new", "start:new"]


async def test_an_unreachable_vault_leaves_the_running_server_alone(env: Env) -> None:
    item_id, executor = await _running(env)
    watcher = env.watcher()
    env.vault.online = False
    # Longer than the values read last may be used.
    client = (await env.connections.acquire("home", user_email=ALICE)).client
    client._max_stale = env.connections._max_stale = timedelta(0)
    env.clock[0] += 60

    await watcher.check_executor(EXECUTOR)

    assert (await executor.call("key")).output == "key=first-key"
    [issue] = runtime_value_issues(await env.metadata(), "mcp-1")
    assert (issue["code"], issue["severity"]) == ("value_vault_unavailable", "warning")

    env.vault.online = True
    client._max_stale = env.connections._max_stale = timedelta(hours=24)
    env.clock[0] += 60
    requests = env.vault.api_calls
    await watcher.check_executor(EXECUTOR)

    # Taking a warning away is no reason to ask the vault once more.
    assert env.vault.api_calls - requests == 1

    assert runtime_value_issues(await env.metadata(), "mcp-1") == []
    assert env.probe_log() == ["start:first-key"]


@BOTH
async def test_a_revoked_value_stops_the_server_and_its_return_starts_it(env: Env) -> None:
    _, executor = await _running(env)
    watcher = env.watcher()
    await env.credentials.revoke_credential("weather", ALICE)

    await watcher.check_executor(EXECUTOR)

    assert env.probe_log() == ["start:first-key", "stop:first-key"]
    refused = await executor.call("key")
    assert refused.is_error
    assert refused.metadata["code"] == "mcp_server_not_running"
    assert "revoked" in refused.output
    [issue] = runtime_value_issues(await env.metadata(), "mcp-1")
    assert (issue["code"], issue["severity"]) == ("value_inactive", "error")
    row = await env.executor_row()
    assert not [tool for tool in row.observed_tools if tool["source"]["type"] == "local_mcp"]

    # Unchanged state is not worked on again.
    methods = list(executor.methods)
    await watcher.check_executor(EXECUTOR)
    assert executor.methods == methods

    await env.credentials.delete_credential("weather", ALICE)
    await env.builtin("replacement")
    async with env.session_factory() as session:
        server = await env.server_row()
        await session.execute(
            update(MCPServerRow).values(env={**server.env, "API_KEY": "$credential:weather.token"})
        )
        await session.commit()
    env.clock[0] += 1
    await watcher.check_executor(EXECUTOR, forget_backoff=True)

    assert (await executor.call("key")).output == "key=replacement"
    assert runtime_value_issues(await env.metadata(), "mcp-1") == []
    row = await env.executor_row()
    assert [tool for tool in row.observed_tools if tool["source"]["type"] == "local_mcp"]


async def test_a_server_that_refuses_the_new_value_stays_down_with_a_reason(env: Env) -> None:
    item_id, executor = await _running(env)
    watcher = env.watcher()
    env.rotate(item_id, "rejected")

    await watcher.check_executor(EXECUTOR)

    # Never back to the old key, which may have been withdrawn because it leaked.
    assert env.probe_log() == ["start:first-key", "stop:first-key", "rejected"]
    refused = await executor.call("key")
    assert refused.metadata["code"] == "mcp_server_not_running"
    issues = runtime_value_issues(await env.metadata(), "mcp-1")
    assert {issue["code"] for issue in issues} == {"mcp_rotation_failed"}
    assert "first-key" not in str(await env.metadata())

    # Retried with growing pauses, not at every check.
    await watcher.check_executor(EXECUTOR)
    assert env.probe_log().count("rejected") == 1
    env.clock[0] += 61
    await watcher.check_executor(EXECUTOR)
    assert env.probe_log().count("rejected") == 2
    env.clock[0] += 61
    await watcher.check_executor(EXECUTOR)
    assert env.probe_log().count("rejected") == 2

    env.rotate(item_id, "third-key")
    await watcher.check_executor(EXECUTOR, forget_backoff=True)
    assert (await executor.call("key")).output == "key=third-key"
    assert runtime_value_issues(await env.metadata(), "mcp-1") == []


HTTP = {
    "transport": "streamable_http",
    "url": "https://mcp.example.org/mcp",
    "headers": {"Authorization": "Bearer $credential:weather.password"},
    "auth_config": {"type": "static_headers"},
}


async def test_waiting_after_a_failed_rotation_does_not_delay_a_stop_or_another_value(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    watcher = env.watcher()
    env.rotate(item_id, "rejected")
    for _ in range(4):
        env.clock[0] += 600
        await watcher.check_executor(EXECUTOR)
    assert not http_clients[0].closed  # still the last value that worked
    attempts = len(http_clients)
    await watcher.check_executor(EXECUTOR)
    assert len(http_clients) == attempts

    env.rotate(item_id, "second-key")
    await watcher.check_executor(EXECUTOR)
    assert await executor.call("key") == "Bearer second-key"

    env.rotate(item_id, "rejected")
    await watcher.check_executor(EXECUTOR)
    env.vault.ciphers.clear()
    env.vault.revision += 1
    env.clock[0] += 31
    await watcher.check_executor(EXECUTOR)
    assert (await executor.call("key")).metadata["code"] == "mcp_server_not_running"


async def test_correcting_a_refused_token_starts_the_server(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item(password="rejected")
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    watcher = env.watcher()
    [status] = (await env.metadata())["mcp_servers"]
    assert (status["status"], status["status_code"]) == ("failed", 401)
    await watcher.check_executor(EXECUTOR)
    assert len(http_clients) == 1  # the same token would be refused again

    env.rotate(item_id, "second-key")
    await watcher.check_executor(EXECUTOR)

    assert await executor.call("key") == "Bearer second-key"


async def test_a_handover_is_reported_even_when_running_calls_prevent_the_swap(
    env: Env, http_clients: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP, timeout_seconds=1)
    executor = await env.connect()
    executor.runner._mcp_client_active_calls["mcp-1"] = 1
    env.rotate(item_id, "second-key")
    watcher = env.watcher()

    await watcher.check_executor(EXECUTOR)

    assert http_clients[-1].headers["Authorization"] == "Bearer second-key"
    assert await env.viewed() == [item_id, item_id]
    assert not http_clients[0].closed
    executor.runner._mcp_client_active_calls["mcp-1"] = 0
    await watcher.check_executor(EXECUTOR)
    assert await executor.call("key") == "Bearer second-key"


async def test_a_call_finishes_before_the_restart_and_the_next_one_waits_for_it(env: Env) -> None:
    item_id, executor = await _running(env)
    running = asyncio.create_task(executor.call("wait", seconds=1))
    await asyncio.sleep(0.2)
    env.rotate(item_id, "second-key")
    check = asyncio.create_task(env.watcher().check_executor(EXECUTOR))
    while "mcp-1" not in executor.runner._mcp_replacements:
        await asyncio.sleep(0.01)

    following = await executor.call("key")

    assert (await running).output == "key=first-key"
    assert following.output == "key=second-key"
    await check


async def test_an_older_executor_is_not_asked_to_restart_a_stdio_server(env: Env) -> None:
    item_id, executor = await _running(env, replaces=False)
    env.rotate(item_id, "second-key")
    watcher = env.watcher()

    await watcher.check_executor(EXECUTOR)
    await watcher.check_executor(EXECUTOR)

    assert executor.methods == ["executor.configure"]
    assert (await executor.call("key")).output == "key=first-key"
    [issue] = runtime_value_issues(await env.metadata(), "mcp-1")
    assert (issue["code"], issue["severity"]) == ("mcp_rotation_needs_executor_update", "warning")


async def _forget_revisions(env: Env) -> None:
    """The stored state as a controller that did not track values left it."""

    metadata = await env.metadata()
    metadata.pop("mcp_credential_revisions")
    async with env.session_factory() as session:
        await session.execute(update(ExecutorRow).values(runtime_metadata=metadata))
        await session.commit()


async def test_a_server_that_was_down_before_the_upgrade_restarts_nothing(env: Env) -> None:
    await env.builtin("value")
    await env.server(command="/nonexistent", env={"API_KEY": "$credential:weather.token"})
    executor = await env.connect(replaces=False)
    await _forget_revisions(env)

    await env.watcher().check_executor(EXECUTOR)

    row = await env.executor_row()
    assert row.applied_config_version == row.desired_config_version
    assert executor.methods == ["executor.configure"]


async def test_an_upgraded_controller_does_not_restart_servers_it_never_tracked(env: Env) -> None:
    _, executor = await _running(env)
    await _forget_revisions(env)
    watcher = env.watcher()

    await watcher.check_executor(EXECUTOR)
    await watcher.check_executor(EXECUTOR)

    assert executor.methods == ["executor.configure"]
    assert env.probe_log() == ["start:first-key"]


async def test_a_pending_configuration_is_left_to_the_reconcile(env: Env) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "second-key")
    await env.assign()  # raises the desired version without applying it

    await env.watcher().check_executor(EXECUTOR)

    assert executor.methods == ["executor.configure"]


async def test_a_changed_value_is_applied_at_once_and_a_foreign_replica_is_asked(env: Env) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "second-key")
    watcher = env.watcher()

    watcher.check_owner_soon(ALICE)
    await asyncio.gather(*watcher._checks)
    assert (await executor.call("key")).output == "key=second-key"

    asked: list[tuple[str, dict[str, Any]]] = []

    class Forwarded:
        async def rpc_call(self, method: str, params: dict[str, Any], **_: Any) -> dict[str, Any]:
            asked.append((method, params))
            return {}

    env.websocket.connections.clear()
    env.websocket.forwarded[EXECUTOR] = Forwarded()
    watcher.check_owner_soon(ALICE)
    watcher.check_owner_soon("bob@example.com")
    await asyncio.gather(*watcher._checks)
    assert asked == [("executor.mcp.check_values", {"executor_id": EXECUTOR})]


async def _status(env: Env) -> dict[str, Any]:
    [status] = (await env.metadata())["mcp_servers"]
    return status


def _hold_starts(
    monkeypatch: pytest.MonkeyPatch, executor: Any
) -> tuple[asyncio.Event, asyncio.Event]:
    """Keep the executor in the middle of a restart: ``(it got there, let it go on)``."""

    starting, go_on = asyncio.Event(), asyncio.Event()
    start = executor.runner._prepare_mcp_runtime

    async def held(*args: Any) -> Any:
        starting.set()
        await go_on.wait()
        return await start(*args)

    monkeypatch.setattr(executor.runner, "_prepare_mcp_runtime", held)
    return starting, go_on


@BOTH
async def test_a_restart_that_outlives_its_replica_is_not_taken_for_success(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "rejected")
    starting, go_on = _hold_starts(monkeypatch, executor)
    dying = asyncio.create_task(env.watcher().check_executor(EXECUTOR))
    await starting.wait()

    # The old process is gone and the new one is not up yet when the executor reconnects.
    second = env.replica()
    connection = await second.take_over(env, executor)
    dying.cancel()
    go_on.set()
    await second.watcher().check_executor(EXECUTOR)

    assert (await _status(env))["status"] == "failed"
    [issue] = runtime_value_issues(await env.metadata(), "mcp-1")
    assert issue["code"] == "mcp_rotation_failed"
    env.rotate(item_id, "third-key")
    await second.watcher().check_executor(EXECUTOR)
    assert (await connection.call("key")).output == "key=third-key"
    assert (await _status(env))["status"] == "ready"


@BOTH
async def test_a_replica_that_takes_over_a_running_restart_does_not_repeat_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "second-key")
    starting, go_on = _hold_starts(monkeypatch, executor)
    dying = asyncio.create_task(env.watcher().check_executor(EXECUTOR))
    await starting.wait()

    second = env.replica()
    connection = await second.take_over(env, executor)
    dying.cancel()
    go_on.set()
    await second.watcher().check_executor(EXECUTOR)
    calls = list(connection.methods)
    await second.watcher().check_executor(EXECUTOR)

    assert (await connection.call("key")).output == "key=second-key"
    assert env.probe_log() == ["start:first-key", "stop:first-key", "start:second-key"]
    assert connection.methods == calls
    # The first start, the replica that died without an answer, and the one that got it.
    assert await env.viewed() == [item_id] * 3


async def test_a_start_whose_answer_was_lost_is_shown_after_the_reconnect(env: Env) -> None:
    item_id, executor = await _running(env)
    await env.credentials.revoke_credential("weather", ALICE)
    await env.watcher().check_executor(EXECUTOR)
    assert (await _status(env))["status"] == "failed"
    await env.credentials.delete_credential("weather", ALICE)
    await env.link(item_id)
    executor.lose_replies = True
    with pytest.raises(ConnectionError):
        await env.watcher().check_executor(EXECUTOR)

    second = env.replica()
    await second.take_over(env, executor)
    await second.watcher().check_executor(EXECUTOR)

    assert env.probe_log() == ["start:first-key", "stop:first-key", "start:first-key"]
    assert (await _status(env))["status"] == "ready"
    tools = (await env.executor_row()).observed_tools
    assert [tool for tool in tools if tool["source"]["type"] == "local_mcp"]


async def test_checks_on_two_replicas_at_once_restart_a_server_once(env: Env) -> None:
    item_id, executor = await _running(env)
    second = env.replica()
    # For a moment after a reconnect the previous replica may still think it is connected.
    second.websocket.connections[EXECUTOR] = executor
    env.rotate(item_id, "second-key")
    watchers = [env.watcher(), second.watcher()]

    await asyncio.gather(
        *(watcher.check_executor(EXECUTOR) for watcher in watchers for _ in range(3))
    )

    assert env.probe_log() == ["start:first-key", "stop:first-key", "start:second-key"]
    assert (await executor.call("key")).output == "key=second-key"


@pytest.mark.parametrize("online", [True, False], ids=["checked lately", "vault down"])
async def test_a_replica_with_an_old_copy_of_the_vault_does_not_bring_back_the_old_value(
    env: Env, online: bool
) -> None:
    item_id, executor = await _running(env)
    second = env.replica()
    env.clock[0] += 20
    await second.credentials.resolve_owner_value("weather", "password", user_email=ALICE)
    env.rotate(item_id, "second-key")
    env.clock[0] -= 20  # 11 seconds after the second replica looked, 31 after the first one
    await env.watcher().check_executor(EXECUTOR)
    assert (await executor.call("key")).output == "key=second-key"
    if not online:
        env.vault.online = False
        env.clock[0] += 60

    connection = await second.take_over(env, executor)
    watcher = second.watcher()
    await watcher.check_executor(EXECUTOR)

    assert (await connection.call("key")).output == "key=second-key"
    codes = [issue["code"] for issue in runtime_value_issues(await env.metadata(), "mcp-1")]
    assert codes == ([] if online else ["value_vault_unavailable"])
    env.vault.online = True
    env.clock[0] += 60
    await watcher.check_executor(EXECUTOR)
    assert runtime_value_issues(await env.metadata(), "mcp-1") == []
    assert env.probe_log() == ["start:first-key", "stop:first-key", "start:second-key"]


async def test_a_reconnect_does_not_reload_an_http_server_with_an_old_value(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    second = env.replica()
    await second.credentials.resolve_owner_value("weather", "password", user_email=ALICE)
    env.rotate(item_id, "second-key")
    await env.watcher().check_executor(EXECUTOR)
    env.clock[0] -= 31

    connection = await second.take_over(env, executor)
    await reload_mcp_server_credentials(second.app, EXECUTOR, "mcp-1")

    assert await connection.call("key") == "Bearer second-key"
    assert [client.headers["Authorization"] for client in http_clients] == [
        "Bearer first-key",
        "Bearer second-key",
    ]


@pytest.mark.parametrize("running", ["replacement", "reload"])
async def test_a_reload_behind_a_running_change_does_not_undo_it(
    env: Env, http_clients: list[Any], monkeypatch: pytest.MonkeyPatch, running: str
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    second = env.replica()
    await second.credentials.resolve_owner_value("weather", "password", user_email=ALICE)
    starting, go_on = _hold_starts(monkeypatch, executor)
    env.rotate(item_id, "second-key")
    dying = asyncio.create_task(
        env.watcher().check_executor(EXECUTOR)
        if running == "replacement"
        else reload_mcp_server_credentials(env.app, EXECUTOR, "mcp-1")
    )
    await starting.wait()
    env.clock[0] -= 31

    # The executor still reports the old value, which is all the second replica knows.
    connection = await second.take_over(env, executor)
    dying.cancel()
    reload = asyncio.create_task(reload_mcp_server_credentials(second.app, EXECUTOR, "mcp-1"))
    await asyncio.sleep(0.2)
    go_on.set()
    await reload

    assert await connection.call("key") == "Bearer second-key"
    assert len(http_clients) == 2
    # The replica that stopped waiting for the answer had handed the value over.
    assert await env.viewed() == [item_id, item_id]
    await second.watcher().check_executor(EXECUTOR)
    assert (await env.metadata())["mcp_unsettled_servers"] == []


async def test_a_reload_does_not_hide_that_a_start_was_not_answered(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item(password="rejected")
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    assert (await _status(env))["status"] == "failed"
    env.rotate(item_id, "second-key")
    executor.lose_replies = True
    with pytest.raises(ConnectionError):
        await env.watcher().check_executor(EXECUTOR)

    second = env.replica()
    await second.take_over(env, executor)
    await reload_mcp_server_credentials(second.app, EXECUTOR, "mcp-1")
    await second.watcher().check_executor(EXECUTOR)

    assert (await _status(env))["status"] == "ready"
    assert len(http_clients) == 2


async def test_an_older_executor_settles_a_reload_that_was_not_answered(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect(replaces=False)
    env.rotate(item_id, "second-key")
    executor.lose_replies = True
    with pytest.raises(ConnectionError):
        await env.watcher().check_executor(EXECUTOR)

    second = env.replica()
    connection = await second.take_over(env, executor)
    await second.watcher().check_executor(EXECUTOR)
    calls = list(connection.methods)
    await second.watcher().check_executor(EXECUTOR)

    assert await connection.call("key") == "Bearer second-key"
    assert calls == connection.methods == ["executor.mcp.reload_credentials"]


async def test_a_vault_that_confirmed_nothing_is_not_asked_by_every_reader(env: Env) -> None:
    await env.link(env.vault_item())
    await env.credentials.resolve_owner_value("weather", "password", user_email=ALICE)
    # The copy is older than it may be used, and the vault does not answer.
    client = (await env.connections.acquire("home", user_email=ALICE)).client
    client._max_stale = env.connections._max_stale = timedelta(0)
    env.vault.api_status = 503
    env.clock[0] += 60
    requests = env.vault.api_calls

    for _ in range(3):
        with pytest.raises(CredentialAccessError):
            await env.credentials.resolve_owner_value(
                "weather", "password", user_email=ALICE, confirm=SourceConfirmation()
            )

    assert env.vault.api_calls - requests == 1


async def test_a_vault_that_does_not_answer_is_asked_once_for_all_servers(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    names = ["mcp-1", "mcp-2", "mcp-3"]
    for name in names:
        await env.server(name, **{**HTTP, "name": name})
    executor = await env.connect()
    second = env.replica()
    await second.credentials.resolve_owner_value("weather", "password", user_email=ALICE)
    env.rotate(item_id, "second-key")
    await env.watcher().check_executor(EXECUTOR)
    connected = len(http_clients)

    env.vault.api_status = 503
    await second.take_over(env, executor)
    requests = env.vault.api_calls
    await second.watcher().check_executor(EXECUTOR)

    assert env.vault.api_calls - requests == 1
    assert len(http_clients) == connected
    for name in names:
        [issue] = runtime_value_issues(await env.metadata(), name)
        assert issue["code"] == "value_vault_unavailable"


async def test_a_value_that_was_never_sent_is_not_reported_as_viewed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id, executor = await _running(env)
    env.rotate(item_id, "second-key")

    async def refuse(*_: Any, **__: Any) -> dict[str, Any]:
        raise ExecutorDeliveryError("circuit open", DeliveryState.NOT_SENT)

    with monkeypatch.context() as patched:
        patched.setattr(executor, "rpc_call", refuse)
        with pytest.raises(ExecutorDeliveryError):
            await env.watcher().check_executor(EXECUTOR)
    assert await env.viewed() == [item_id]

    await env.watcher().check_executor(EXECUTOR)
    assert (await executor.call("key")).output == "key=second-key"
    assert await env.viewed() == [item_id, item_id]


async def test_a_lost_start_is_shown_even_when_the_next_value_does_not_work(
    env: Env, http_clients: list[Any]
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await env.server(**HTTP)
    executor = await env.connect()
    await env.credentials.revoke_credential("weather", ALICE)
    await env.watcher().check_executor(EXECUTOR)
    await env.credentials.delete_credential("weather", ALICE)
    await env.link(item_id)
    executor.lose_replies = True
    with pytest.raises(ConnectionError):
        await env.watcher().check_executor(EXECUTOR)

    env.rotate(item_id, "rejected")
    second = env.replica()
    connection = await second.take_over(env, executor)
    await second.watcher().check_executor(EXECUTOR)

    assert await connection.call("key") == "Bearer first-key"
    assert (await _status(env))["status"] == "ready"
    [issue] = runtime_value_issues(await env.metadata(), "mcp-1")
    assert (issue["code"], issue["severity"]) == ("mcp_rotation_failed", "warning")
    tools = (await env.executor_row()).observed_tools
    assert [tool for tool in tools if tool["source"]["type"] == "local_mcp"]
    # The first start, the one whose answer was lost, and the refused one.
    assert await env.viewed() == [item_id] * 3


async def test_an_old_copy_of_the_vault_does_not_stop_a_server(env: Env) -> None:
    await env.builtin("first-key")
    await env.server(**env.probe(API_KEY="$credential:weather.token"))
    executor = await env.connect()
    second = env.replica()
    seen = env.vault_item(name="Seen")
    await env.link(seen, "seen")
    await second.credentials.resolve_owner_value("seen", "password", user_email=ALICE)
    # The value moves into an item that the second replica has not seen yet.
    item_id = env.vault_item()
    env.vault.revision += 1
    await env.credentials.delete_credential("weather", ALICE)
    await env.link(item_id, "other")
    async with env.session_factory() as session:
        await session.execute(
            update(MCPServerRow).values(
                env={**(await env.server_row()).env, "API_KEY": "$credential:other.password"}
            )
        )
        await session.commit()

    connection = await second.take_over(env, executor)
    await second.watcher().check_executor(EXECUTOR)

    assert (await connection.call("key")).output == "key=first-key"
    assert "stop:first-key" not in env.probe_log()


async def test_stopping_the_watcher_leaves_no_task(env: Env) -> None:
    watcher = env.watcher()
    watcher.start()
    watcher.check_soon(EXECUTOR)

    await watcher.stop()

    assert not [task for task in asyncio.all_tasks() if task.get_name().startswith("mcp-value")]
