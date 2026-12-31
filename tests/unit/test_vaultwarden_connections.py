"""The runtime of user-defined vault connections: lazy clients, validity, eviction, state, tests."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy import schema as sa_schema
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.credentials.external import UnknownExternalConnectionError
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAuthError,
    VaultwardenClient,
    VaultwardenUnavailableError,
)
from cognis.providers.credentials.vaultwarden_connection import (
    ERROR_CODES,
    VaultwardenConnections,
    error_code,
    replica_id_for,
)
from cognis.providers.credentials.vaultwarden_servers import SERVER_CATALOG, endpoints_for
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, CredentialStoreConnectionRow
from cognis.store.queries import create_user
from tests.unit.store_connections import add_store_connection
from tests.unit.vaultwarden_fake import ACCOUNT_PAYLOAD, CLIENT_SECRET, FakeServer

ALICE = "alice@example.org"
BOB = "bob@example.org"
WALL_START = datetime(2026, 12, 1, tzinfo=UTC)
PASSWORD_VALUE = "manager-password-5d3e"
CONNECTION = "home"


class _Env(SimpleNamespace):
    server: FakeServer
    manager: VaultwardenConnections
    provider: EncryptedDBCredentialsProvider
    factory: Any
    clock: list[float]
    item_id: str
    built: list[httpx.AsyncClient]
    make_manager: Callable[..., VaultwardenConnections]


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def env(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[_Env]:
    admin = None
    schema = f"vault_connections_{uuid.uuid4().hex}"
    if request.param == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(sa_schema.CreateSchema(schema))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": f'"{schema}"'}}
        )
    else:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'vault.db'}")
    managers: list[VaultwardenConnections] = []
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        key_path = tmp_path / "key"
        key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
        provider = EncryptedDBCredentialsProvider(factory, str(key_path))
        async with factory() as session:
            for email in (ALICE, BOB):
                await create_user(session, email=email, name=email, password_hash="h", role="user")
            await session.commit()
        server = FakeServer()
        item_id = server.add(server.item_key_cipher(login={"password": PASSWORD_VALUE}))
        clock = [1000.0]
        built: list[httpx.AsyncClient] = []

        def http_client() -> httpx.AsyncClient:
            client = httpx.AsyncClient(transport=httpx.MockTransport(server.handler))
            built.append(client)
            return client

        async def never(_: float) -> None:
            await asyncio.sleep(3600)

        def make_manager(**overrides: Any) -> VaultwardenConnections:
            arguments: dict[str, Any] = {
                "session_factory": factory,
                "read_account": provider.read_owner_credential,
                "replica_id": "unit-replica",
                "clock": lambda: clock[0],
                "wall_clock": lambda: WALL_START + timedelta(seconds=clock[0] - 1000),
                "sleep": never,
                "http_client_factory": http_client,
                "flush_delay": 0.0,
            }
            manager = VaultwardenConnections(**{**arguments, **overrides})
            managers.append(manager)
            return manager

        await add_store_connection(provider, factory, ALICE, CONNECTION)
        yield _Env(
            server=server,
            manager=make_manager(),
            provider=provider,
            factory=factory,
            clock=clock,
            item_id=item_id,
            built=built,
            make_manager=make_manager,
        )
    finally:
        for manager in managers:
            await manager.aclose()
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema, cascade=True))
            await admin.dispose()


async def _row(env: _Env) -> Any:
    async with env.factory() as session:
        return (
            await session.execute(
                select(CredentialStoreConnectionRow).where(
                    CredentialStoreConnectionRow.connection_id == CONNECTION
                )
            )
        ).scalar_one()


async def _set(env: _Env, **values: Any) -> None:
    async with env.factory() as session:
        await session.execute(
            update(CredentialStoreConnectionRow)
            .where(CredentialStoreConnectionRow.connection_id == CONNECTION)
            .values(**values)
        )
        await session.commit()


async def _state(manager: VaultwardenConnections) -> str:
    """The manager's replica state for the row as it is stored now."""

    binding = await manager._read_binding(CONNECTION)
    assert binding is not None
    return manager.replica_state(
        CONNECTION, revision=binding.revision, credential_version=binding.credential_version
    )


def _is_dropped(client: VaultwardenClient) -> bool:
    return client._snapshot is None and client._master_password is None


def _vault_tasks(*, sweeper: bool = False) -> list[asyncio.Task[Any]]:
    """Unlock, event and close tasks still running; the idle sweep ends at its next round."""

    return [
        task
        for task in asyncio.all_tasks()
        if task.get_name().startswith("vaultwarden-")
        and (sweeper or task.get_name() != "vaultwarden-sweep")
        and not task.done()
    ]


# -- lazy client and unlock -----------------------------------------------------------------


async def test_nothing_is_built_or_contacted_until_the_first_use(env: _Env) -> None:
    assert env.built == [] and env.server.token_calls == 0
    assert (await _state(env.manager)) == "idle"
    assert env.manager.health() == []

    handle = await env.manager.acquire(CONNECTION, user_email=ALICE)

    assert len(env.built) == 1 and env.server.token_calls >= 1
    assert (await _state(env.manager)) == "ready"
    assert await handle.client.resolve(env.item_id, "password") == PASSWORD_VALUE
    assert env.manager.health()[0].state == "ready"


async def test_the_device_is_derived_from_connection_and_replica_without_configuration(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    other = env.make_manager(replica_id="other-replica")
    seen: list[str] = []
    original = env.server.handler

    async def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/connect/token"):
            seen.append(dict(httpx.QueryParams(request.content.decode()))["deviceIdentifier"])
        return await original(request)

    env.server.handler = spy  # type: ignore[method-assign]
    await other.acquire(CONNECTION, user_email=ALICE)

    from cognis.providers.credentials.vaultwarden_connection import device_identity

    assert seen == [device_identity(CONNECTION, "other-replica")[0]]
    assert device_identity(CONNECTION, "other-replica")[0] != device_identity(
        CONNECTION, "unit-replica"
    )

    monkeypatch.delenv("COGNIS_CONTROLLER_ID", raising=False)
    monkeypatch.setattr("socket.gethostname", lambda: "host-7")
    assert replica_id_for("controller-random", explicit=False) == "host-7"
    assert replica_id_for("cognis-0", explicit=True) == "cognis-0"


async def test_the_unlock_wait_is_bounded_and_a_later_use_succeeds(env: _Env) -> None:
    manager = env.make_manager(unlock_timeout=0.05)
    env.server.token_gate = asyncio.Event()
    env.server.token_gate_call = 1

    with pytest.raises(VaultwardenUnavailableError):
        await manager.acquire(CONNECTION, user_email=ALICE)
    assert (await _state(manager)) == "unlocking"

    env.server.token_gate.set()
    handle = await manager.acquire(CONNECTION, user_email=ALICE)
    assert await handle.client.resolve(env.item_id, "password") == PASSWORD_VALUE
    assert len(env.built) == 1


async def test_a_failed_unlock_retries_in_the_background_while_the_connection_is_used(
    env: _Env,
) -> None:
    delays: list[float] = []
    release = asyncio.Event()

    async def sleep(delay: float) -> None:
        if delay == 60.0:  # the idle sweep's own pause
            await asyncio.sleep(3600)
        delays.append(delay)
        await release.wait()
        release.clear()

    manager = env.make_manager(sleep=sleep, jitter=lambda: 0.0, initial_delay=5.0)
    env.server.token_status = 503

    with pytest.raises(VaultwardenUnavailableError):
        await manager.acquire(CONNECTION, user_email=ALICE)
    assert manager.health()[0].error_code == "unreachable"
    for _ in range(100):
        if delays:
            break
        await asyncio.sleep(0.01)
    assert delays == [5.0]

    env.server.token_status = 200
    release.set()
    for _ in range(200):
        if (await _state(manager)) == "ready":
            break
        await asyncio.sleep(0.01)
    assert (await _state(manager)) == "ready"
    assert len(env.built) == 1  # the same client unlocked, no second one


# -- validity ------------------------------------------------------------------------------


async def test_a_connection_change_replaces_the_client_and_drops_the_old_keys(env: _Env) -> None:
    first = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    await _set(env, revision=2, name="renamed")

    second = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client

    assert second is not first and _is_dropped(first)
    assert len(env.built) == 2
    assert await second.resolve(env.item_id, "password") == PASSWORD_VALUE


async def test_a_new_account_version_replaces_the_client(env: _Env) -> None:
    first = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client

    await env.provider.upsert_credential(
        credential_id=f"account-{CONNECTION}",
        user_email=ALICE,
        kind="bitwarden_account",
        label="Vault account",
        payload=dict(ACCOUNT_PAYLOAD),
        user_managed=True,
    )
    second = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client

    assert second is not first and _is_dropped(first)


async def test_a_disabled_connection_is_refused_without_network_and_drops_the_keys(
    env: _Env,
) -> None:
    client = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    calls = env.server.token_calls + env.server.api_calls
    await _set(env, enabled=False, revision=2)

    with pytest.raises(UnknownExternalConnectionError):
        await env.manager.acquire(CONNECTION, user_email=ALICE)

    assert env.server.token_calls + env.server.api_calls == calls
    assert _is_dropped(client) and (await _state(env.manager)) == "idle"
    assert await env.manager.owned_connection_ids(ALICE) == []
    assert _vault_tasks() == []
    await env.manager.aclose()
    assert _vault_tasks(sweeper=True) == []


async def test_a_deleted_connection_is_refused_without_network_and_drops_the_keys(
    env: _Env,
) -> None:
    client = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    calls = env.server.token_calls + env.server.api_calls
    async with env.factory() as session:
        await session.execute(
            delete(CredentialStoreConnectionRow).where(
                CredentialStoreConnectionRow.connection_id == CONNECTION
            )
        )
        await session.commit()

    with pytest.raises(UnknownExternalConnectionError):
        await env.manager.acquire(CONNECTION, user_email=ALICE)

    assert env.server.token_calls + env.server.api_calls == calls
    assert _is_dropped(client) and _vault_tasks() == []


async def test_another_users_connection_reads_as_unknown_and_never_touches_the_network(
    env: _Env,
) -> None:
    with pytest.raises(UnknownExternalConnectionError) as foreign:
        await env.manager.acquire(CONNECTION, user_email=BOB)
    with pytest.raises(UnknownExternalConnectionError) as missing:
        await env.manager.acquire("no-such-connection", user_email=BOB)

    assert str(foreign.value) == str(missing.value)
    assert ALICE not in str(foreign.value)
    assert env.built == [] and env.server.token_calls == 0
    with pytest.raises(UnknownExternalConnectionError):
        await env.manager.peek(CONNECTION, user_email=BOB)
    assert await env.manager.owned_connection_ids(BOB) == []


async def test_every_use_reads_the_current_row_and_there_is_no_cache(env: _Env) -> None:
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    reads = 0
    original = env.manager._read_binding

    async def counting(connection_id: str) -> Any:
        nonlocal reads
        reads += 1
        return await original(connection_id)

    env.manager._read_binding = counting  # type: ignore[method-assign]
    for _ in range(5):
        await env.manager.acquire(CONNECTION, user_email=ALICE)
        await env.manager.peek(CONNECTION, user_email=ALICE)

    assert reads == 10  # one SELECT per use, with the clock never moving


async def test_a_change_is_honored_by_the_very_next_use_without_any_clock_advance(
    env: _Env,
) -> None:
    from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections

    provider = env.provider
    connections = env.make_manager()
    # The provider's own resolve path: a source over this manager.
    from cognis.providers.credentials.external import VaultwardenCredentialSource

    source = VaultwardenCredentialSource(connections)
    ref = {"connection_id": CONNECTION, "item_id": env.item_id}
    assert isinstance(connections, VaultwardenConnections)
    assert (await source.resolve(ref, "password", user_email=ALICE)).value == PASSWORD_VALUE
    old = connections._connections[CONNECTION].client
    calls = env.server.token_calls + env.server.api_calls

    await _set(env, enabled=False, revision=2)
    with pytest.raises(UnknownExternalConnectionError):
        await source.resolve(ref, "password", user_email=ALICE)
    assert _is_dropped(old) and env.server.token_calls + env.server.api_calls == calls

    await _set(env, enabled=True, revision=3)
    assert (await source.resolve(ref, "password", user_email=ALICE)).value == PASSWORD_VALUE
    second = connections._connections[CONNECTION].client
    await provider.upsert_credential(
        credential_id=f"account-{CONNECTION}",
        user_email=ALICE,
        kind="bitwarden_account",
        label="Vault account",
        payload=dict(ACCOUNT_PAYLOAD),
        user_managed=True,
    )
    built = len(env.built)
    assert (await source.resolve(ref, "password", user_email=ALICE)).value == PASSWORD_VALUE
    assert len(env.built) == built + 1 and _is_dropped(second)

    async with env.factory() as session:
        await session.execute(
            delete(CredentialStoreConnectionRow).where(
                CredentialStoreConnectionRow.connection_id == CONNECTION
            )
        )
        await session.commit()
    third = connections._connections[CONNECTION].client
    with pytest.raises(UnknownExternalConnectionError):
        await source.resolve(ref, "password", user_email=ALICE)
    assert _is_dropped(third)


async def test_concurrent_uses_during_a_swap_see_one_complete_new_client(env: _Env) -> None:
    first = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    await _set(env, revision=2)

    handles = await asyncio.gather(
        *(env.manager.acquire(CONNECTION, user_email=ALICE) for _ in range(8))
    )

    clients = {handle.client for handle in handles}
    assert len(clients) == 1 and first not in clients
    assert len(env.built) == 2
    (current,) = clients
    assert await current.resolve(env.item_id, "password") == PASSWORD_VALUE
    assert _is_dropped(first)


async def test_a_resolve_holding_the_old_client_finishes_or_fails_cleanly_during_a_swap(
    env: _Env,
) -> None:
    old = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    await _set(env, revision=2)
    new = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client

    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    with pytest.raises(VaultwardenLockedError):  # never a half-built or half-dropped client
        await old.resolve(env.item_id, "password")
    assert await new.resolve(env.item_id, "password") == PASSWORD_VALUE


# -- idle eviction and cancellation --------------------------------------------------------------


async def test_an_idle_connection_is_closed_with_its_tasks_and_keys(env: _Env) -> None:
    manager = env.make_manager(idle_timeout=3600.0)
    client = (await manager.acquire(CONNECTION, user_email=ALICE)).client
    assert _vault_tasks()

    env.clock[0] += 3599
    await manager.sweep()
    assert (await _state(manager)) == "ready"

    env.clock[0] += 2
    await manager.sweep()

    assert (await _state(manager)) == "idle"
    assert _is_dropped(client) and _vault_tasks() == []
    again = (await manager.acquire(CONNECTION, user_email=ALICE)).client  # lazily rebuilt
    assert again is not client and await again.resolve(env.item_id, "password") == PASSWORD_VALUE


async def test_the_sweep_drops_a_disabled_connection_nobody_uses(env: _Env) -> None:
    client = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    async with env.factory() as session:
        await session.execute(
            update(CredentialStoreConnectionRow)
            .where(CredentialStoreConnectionRow.connection_id == CONNECTION)
            .values(enabled=False, revision=2)
        )
        await session.commit()

    await env.manager.sweep()

    assert _is_dropped(client) and (await _state(env.manager)) == "idle"


async def test_cancelling_during_the_unlock_leaves_nothing_behind(env: _Env) -> None:
    env.server.token_gate = asyncio.Event()
    env.server.token_gate_call = 1
    task = asyncio.ensure_future(env.manager.acquire(CONNECTION, user_email=ALICE))
    await asyncio.wait_for(env.server.token_entered.wait(), 10)
    client = env.manager._connections[CONNECTION].client

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await env.manager.aclose()

    assert _vault_tasks() == []
    assert _is_dropped(client) and (await _state(env.manager)) == "idle"
    assert _vault_tasks(sweeper=True) == []


async def test_closing_the_manager_twice_is_safe_and_refuses_later_use(env: _Env) -> None:
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    await env.manager.aclose()
    await env.manager.aclose()

    with pytest.raises(Exception, match="closed"):
        await env.manager.acquire(CONNECTION, user_email=ALICE)
    assert _vault_tasks() == []


# -- persisted state -----------------------------------------------------------------------------


async def test_a_failure_persists_a_typed_code_and_never_the_server_message(env: _Env) -> None:
    env.server.token_status = 400  # the fake echoes the client secret in its error body

    with pytest.raises(VaultwardenAuthError):
        await env.manager.acquire(CONNECTION, user_email=ALICE)
    for _ in range(100):
        if (await _row(env)).last_error_code is not None:
            break
        await asyncio.sleep(0.01)

    row = await _row(env)
    assert row.last_error_code == "auth_failed" and row.last_error_at is not None
    assert row.last_error_code in ERROR_CODES
    assert CLIENT_SECRET not in repr(vars(row))
    assert row.last_ok_at is None
    assert int(row.revision) == 1  # recording state is not a connection change


async def test_a_successful_unlock_persists_last_ok_at(env: _Env) -> None:
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    for _ in range(100):
        if (await _row(env)).last_ok_at is not None:
            break
        await asyncio.sleep(0.01)

    row = await _row(env)
    assert row.last_ok_at is not None and row.last_error_code is None
    assert int(row.revision) == 1


async def test_state_writes_are_throttled_per_connection_and_state(env: _Env) -> None:
    manager = env.make_manager(state_write_interval=60.0)
    await manager._persist(CONNECTION, 1, "unreachable")
    first = (await _row(env)).last_error_at
    env.clock[0] += 30
    await manager._persist(CONNECTION, 1, "protocol_error")
    row = await _row(env)
    assert (row.last_error_code, row.last_error_at) == ("unreachable", first)

    await manager._persist(CONNECTION, 1, None)  # a different state has its own window
    assert (await _row(env)).last_ok_at is not None

    env.clock[0] += 31
    await manager._persist(CONNECTION, 1, "protocol_error")
    assert (await _row(env)).last_error_code == "protocol_error"


async def test_a_stale_revision_never_overwrites_the_state_of_a_newer_connection(
    env: _Env,
) -> None:
    await _set(env, revision=2)

    await env.manager._persist(CONNECTION, 1, "auth_failed")

    assert (await _row(env)).last_error_code is None


async def test_a_missing_or_invalid_account_is_a_typed_state(env: _Env) -> None:
    await env.provider.upsert_credential(
        credential_id=f"account-{CONNECTION}",
        user_email=ALICE,
        kind="bitwarden_account",
        label="Vault account",
        payload={**ACCOUNT_PAYLOAD, "client_secret": "x"},
        user_managed=True,
    )
    async with env.factory() as session:
        from cognis.store.models import CredentialRow

        await session.execute(
            update(CredentialRow)
            .where(CredentialRow.credential_id == f"account-{CONNECTION}")
            .values(status="revoked")
        )
        await session.commit()

    with pytest.raises(Exception) as excinfo:
        await env.manager.acquire(CONNECTION, user_email=ALICE)

    assert error_code(excinfo.value) == "account_invalid"
    assert env.built == []
    assert (await _row(env)).last_error_code == "account_invalid"


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda s: setattr(s, "online", False), "unreachable"),
        (lambda s: setattr(s, "token_status", 429), "rate_limited"),
        (lambda s: setattr(s, "token_status", 401), "auth_failed"),
        (lambda s: s.api_queue.extend(["malformed"] * 3), "protocol_error"),
    ],
)
async def test_the_unlock_failure_codes(env: _Env, setup: Callable[[Any], None], code: str) -> None:
    setup(env.server)

    result = await env.manager.test(
        user_email=ALICE,
        credential_id=f"account-{CONNECTION}",
        server="custom",
        base_url="https://vault.example.org",
        device_key="draft",
    )

    assert (result.ok, result.item_count, result.collection_count) == (False, None, None)
    assert result.error_code == code


# -- connection test ---------------------------------------------------------------------------


async def test_a_test_counts_items_and_collections_with_a_temporary_client(env: _Env) -> None:
    env.server.add(env.server.item_key_cipher(login={"password": "second"}))

    result = await env.manager.test(
        user_email=ALICE,
        credential_id=f"account-{CONNECTION}",
        server="custom",
        base_url="https://vault.example.org",
        device_key="draft",
    )

    assert (result.ok, result.item_count, result.collection_count, result.error_code) == (
        True,
        2,
        1,
        None,
    )
    assert len(env.built) == 1
    assert (await _state(env.manager)) == "idle"  # not a managed client
    assert (await _row(env)).last_ok_at is None  # a draft persists nothing


async def test_testing_a_saved_connection_persists_its_outcome_like_the_manager(
    env: _Env,
) -> None:
    ok = await env.manager.test(
        user_email=ALICE,
        credential_id=f"account-{CONNECTION}",
        server="custom",
        base_url="https://vault.example.org",
        device_key=CONNECTION,
        connection_id=CONNECTION,
        revision=1,
    )
    assert ok.ok and (await _row(env)).last_ok_at is not None

    env.clock[0] += 61
    env.server.token_status = 400
    failed = await env.manager.test(
        user_email=ALICE,
        credential_id=f"account-{CONNECTION}",
        server="custom",
        base_url="https://vault.example.org",
        device_key=CONNECTION,
        connection_id=CONNECTION,
        revision=1,
    )
    assert failed.error_code == "auth_failed"
    assert (await _row(env)).last_error_code == "auth_failed"
    assert CLIENT_SECRET not in repr(failed)


async def test_a_test_of_someone_elses_account_credential_is_account_missing(env: _Env) -> None:
    result = await env.manager.test(
        user_email=BOB,
        credential_id=f"account-{CONNECTION}",
        server="custom",
        base_url="https://vault.example.org",
        device_key="draft",
    )

    assert result.error_code == "account_missing" and env.server.token_calls == 0


# -- endpoints ---------------------------------------------------------------------------------


def test_the_endpoints_of_each_server_are_exact() -> None:
    us = endpoints_for("bitwarden_us", None)
    eu = endpoints_for("bitwarden_eu", None)
    custom = endpoints_for("custom", "https://vault.example.org:8443/")
    prefixed = endpoints_for("custom", "https://example.org/vaultwarden")

    assert (us.identity, us.api, us.events) == (
        "https://identity.bitwarden.com",
        "https://api.bitwarden.com",
        "https://events.bitwarden.com",
    )
    assert (eu.identity, eu.api, eu.events) == (
        "https://identity.bitwarden.eu",
        "https://api.bitwarden.eu",
        "https://events.bitwarden.eu",
    )
    assert (custom.identity, custom.api, custom.events) == (
        "https://vault.example.org:8443/identity",
        "https://vault.example.org:8443/api",
        "https://vault.example.org:8443/events",
    )
    assert prefixed.api == "https://example.org/vaultwarden/api"
    with pytest.raises(ValueError):
        endpoints_for("custom", None)
    with pytest.raises(ValueError):
        endpoints_for("elsewhere", None)
    assert [(s.id, s.verified, s.requires_base_url) for s in SERVER_CATALOG] == [
        ("bitwarden_us", False, False),
        ("bitwarden_eu", False, False),
        ("custom", True, True),
    ]


@pytest.mark.parametrize(
    ("server", "base_url", "identity", "api"),
    [
        (
            "bitwarden_us",
            None,
            "https://identity.bitwarden.com/connect/token",
            "https://api.bitwarden.com/sync?excludeDomains=true",
        ),
        (
            "bitwarden_eu",
            None,
            "https://identity.bitwarden.eu/connect/token",
            "https://api.bitwarden.eu/sync?excludeDomains=true",
        ),
        (
            "custom",
            "https://vault.example.org",
            "https://vault.example.org/identity/connect/token",
            "https://vault.example.org/api/sync?excludeDomains=true",
        ),
    ],
)
async def test_the_client_requests_the_exact_urls_of_each_server(
    env: _Env, server: str, base_url: str | None, identity: str, api: str
) -> None:
    urls: list[str] = []
    prefix = {"identity": "/identity", "api": "/api", "events": "/events"}

    async def cloud(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        host, path = request.url.host, request.url.path
        service = host.split(".")[0] if host.startswith(("identity.", "api.", "events.")) else ""
        rewritten = request.url.copy_with(path=(prefix[service] if service else "") + path)
        if service:
            # The fake serves one host with service prefixes: map the cloud hosts onto it.
            request = httpx.Request(
                request.method, rewritten, headers=request.headers, content=request.content
            )
        return await env.server.handler(request)

    manager = env.make_manager(
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(cloud))
    )
    result = await manager.test(
        user_email=ALICE,
        credential_id=f"account-{CONNECTION}",
        server=server,
        base_url=base_url,
        device_key="draft",
    )

    assert result.ok, result
    assert identity in urls and api in urls
    prelogin = identity.replace("/connect/token", "/accounts/prelogin")
    assert prelogin in urls
    assert any(url.endswith("/accounts/revision-date") for url in urls)


# -- fences: retirement, shutdown, staleness -----------------------------------------------------


async def test_a_refresh_in_flight_during_retirement_publishes_and_serves_nothing(
    env: _Env,
) -> None:
    from cognis.providers.credentials.external import VaultwardenCredentialSource
    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    source = VaultwardenCredentialSource(env.manager)
    ref = {"connection_id": CONNECTION, "item_id": env.item_id}
    old = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    env.server.revision += 1
    env.server.sync_gate = asyncio.Event()
    env.clock[0] += 31  # the next use re-verifies and hangs in the sync
    refresh = asyncio.ensure_future(source.resolve(ref, "password", user_email=ALICE))
    await asyncio.wait_for(env.server.sync_entered.wait(), 10)

    await _set(env, enabled=False, revision=2)
    with pytest.raises(UnknownExternalConnectionError):
        await env.manager.acquire(CONNECTION, user_email=ALICE)  # retires the old client
    env.server.sync_gate.set()

    with pytest.raises(VaultwardenLockedError):
        await refresh
    assert _is_dropped(old)
    with pytest.raises(VaultwardenLockedError):
        await old.resolve(env.item_id, "password")
    with pytest.raises(VaultwardenLockedError):
        old.status()
    assert (await _row(env)).last_error_code is None  # the retired client wrote no state


async def test_an_unchanged_revision_answered_after_retirement_is_a_typed_locked_error(
    env: _Env,
) -> None:
    from cognis.providers.credentials.external import VaultwardenCredentialSource
    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    source = VaultwardenCredentialSource(env.manager)
    ref = {"connection_id": CONNECTION, "item_id": env.item_id}
    old = (await env.manager.acquire(CONNECTION, user_email=ALICE)).client
    env.server.revision_gate = asyncio.Event()
    env.clock[0] += 31  # the next use re-verifies and hangs on the revision check
    refresh = asyncio.ensure_future(source.resolve(ref, "password", user_email=ALICE))
    await asyncio.wait_for(env.server.revision_entered.wait(), 10)

    await _set(env, enabled=False, revision=2)
    with pytest.raises(UnknownExternalConnectionError):
        await env.manager.acquire(CONNECTION, user_email=ALICE)  # retires the old client
    env.server.revision_gate.set()

    with pytest.raises(VaultwardenLockedError):
        await refresh
    assert _is_dropped(old)


async def test_changed_account_keys_on_a_refresh_persist_their_error(env: _Env) -> None:
    from cognis.providers.credentials.external import VaultwardenCredentialSource
    from tests.contract.vaultwarden_support import enc_string, stretch

    source = VaultwardenCredentialSource(env.manager)
    ref = {"connection_id": CONNECTION, "item_id": env.item_id}
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    env.server.token_user_key = enc_string(stretch(os.urandom(32)), os.urandom(64))
    env.server.revision += 1
    env.clock[0] += 31

    with pytest.raises(Exception):  # noqa: B017 - the code, not the class, is asserted below
        await source.resolve(ref, "password", user_email=ALICE)

    assert (await _row(env)).last_error_code == "auth_failed"


async def test_aclose_while_a_use_rereads_the_row_never_starts_a_build(env: _Env) -> None:
    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    reads: list[str] = []

    async def read_account(user_email: str, credential_id: str) -> Any:
        reads.append(credential_id)
        return await env.provider.read_owner_credential(user_email, credential_id)

    manager = env.make_manager(read_account=read_account)
    original = manager._read_binding
    gate, entered = asyncio.Event(), asyncio.Event()
    calls = 0

    async def read_binding(connection_id: str) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:  # the second read happens under the per-connection lock
            entered.set()
            await gate.wait()
        return await original(connection_id)

    manager._read_binding = read_binding  # type: ignore[method-assign]
    use = asyncio.ensure_future(manager.acquire(CONNECTION, user_email=ALICE))
    await asyncio.wait_for(entered.wait(), 10)

    await manager.aclose()
    gate.set()

    with pytest.raises(VaultwardenLockedError):
        await use
    assert reads == [] and manager._connections == {}
    assert _vault_tasks(sweeper=True) == []


async def test_aclose_while_the_account_is_read_publishes_nothing_and_leaves_no_task(
    env: _Env,
) -> None:
    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    gate, entered = asyncio.Event(), asyncio.Event()

    async def read_account(user_email: str, credential_id: str) -> Any:
        entered.set()
        await gate.wait()
        return await env.provider.read_owner_credential(user_email, credential_id)

    manager = env.make_manager(read_account=read_account)
    use = asyncio.ensure_future(manager.acquire(CONNECTION, user_email=ALICE))
    await asyncio.wait_for(entered.wait(), 10)

    await manager.aclose()
    gate.set()

    with pytest.raises(VaultwardenLockedError):
        await use
    assert manager._connections == {} and env.built == []
    assert _vault_tasks(sweeper=True) == []


async def test_aclose_while_the_ssl_context_loads_publishes_nothing_and_leaves_no_task(
    env: _Env,
) -> None:
    import ssl
    import threading

    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    release, entered = threading.Event(), threading.Event()

    def create_context() -> ssl.SSLContext:
        entered.set()
        release.wait(10)
        return ssl.create_default_context()

    manager = env.make_manager(create_ssl_context=create_context, http_client_factory=None)
    use = asyncio.ensure_future(manager.acquire(CONNECTION, user_email=ALICE))
    for _ in range(500):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()

    await manager.aclose()
    release.set()

    with pytest.raises(VaultwardenLockedError):
        await use
    await asyncio.sleep(0.05)  # the released thread finishes into nothing
    assert manager._connections == {} and _vault_tasks(sweeper=True) == []


async def test_the_publication_is_refused_when_the_manager_closed_or_the_row_changed_meanwhile(
    env: _Env,
) -> None:
    from cognis.providers.credentials.vaultwarden import VaultwardenLockedError

    # Reads of one acquire: the fast path, under the lock, and the one that fences the build.
    for mutation in ("close", "change"):
        manager = env.make_manager()
        original = manager._read_binding
        reads = 0

        async def fenced(
            connection_id: str,
            manager: VaultwardenConnections = manager,
            original: Any = original,
            mutation: str = mutation,
        ) -> Any:
            nonlocal reads
            reads += 1
            if reads == 3:
                if mutation == "close":
                    manager._closed = True
                else:
                    await _set(env, revision=int((await _row(env)).revision) + 1)
            return await original(connection_id)

        manager._read_binding = fenced  # type: ignore[method-assign]
        with pytest.raises(VaultwardenLockedError):
            await manager.acquire(CONNECTION, user_email=ALICE)
        assert manager._connections == {} and env.built == []
        assert _vault_tasks(sweeper=True) == []


async def test_a_snapshot_past_max_stale_is_refused_on_every_read_inside_the_check_throttle(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import cognis.providers.credentials.vaultwarden as vaultwarden_module
    from cognis.providers.credentials.external import VaultwardenCredentialSource
    from cognis.providers.credentials.vaultwarden import VaultwardenSnapshotExpiredError

    offset = [0.0]
    monkeypatch.setattr(
        vaultwarden_module, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + offset[0])
    )
    manager = env.make_manager(max_stale=timedelta(seconds=100))
    source = VaultwardenCredentialSource(manager)
    ref = {"connection_id": CONNECTION, "item_id": env.item_id}
    assert (await source.resolve(ref, "password", user_email=ALICE)).value == PASSWORD_VALUE

    offset[0] = 101.0  # one second past the limit; the manager's check window has not lapsed
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await source.resolve(ref, "password", user_email=ALICE)
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await source.field_names(ref, user_email=ALICE)
    peeked = await manager.peek(CONNECTION, user_email=ALICE)  # hands out the client, no read
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await peeked.get_item(env.item_id)
    assert manager.health()[0].state == "error"
    assert manager.health()[0].error_code == "snapshot_expired"

    env.clock[0] += 31  # the next use verifies again and recovers
    assert (await source.resolve(ref, "password", user_email=ALICE)).value == PASSWORD_VALUE


# -- persisted status ---------------------------------------------------------------------------


def _naive(moment: datetime | None) -> datetime | None:
    return None if moment is None else moment.replace(tzinfo=None)


async def test_an_outage_within_max_stale_records_an_error_and_never_moves_last_ok_at(
    env: _Env,
) -> None:
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    for _ in range(100):
        if (await _row(env)).last_ok_at is not None:
            break
        await asyncio.sleep(0.01)
    ok_at = _naive((await _row(env)).last_ok_at)
    assert ok_at is not None

    env.server.online = False
    env.clock[0] += 61  # past the check throttle and the write interval
    await env.manager.acquire(CONNECTION, user_email=ALICE)  # served stale

    row = await _row(env)
    assert row.last_error_code == "unreachable" and row.last_error_at is not None
    assert _naive(row.last_ok_at) == ok_at
    assert env.manager.health()[0].state == "stale"

    env.server.online = True
    env.clock[0] += 61
    await env.manager.acquire(CONNECTION, user_email=ALICE)
    assert _naive((await _row(env)).last_ok_at) > ok_at  # type: ignore[operator]


async def test_the_write_interval_holds_across_replicas(env: _Env) -> None:
    first, second = env.make_manager(), env.make_manager(replica_id="other-replica")
    await first.acquire(CONNECTION, user_email=ALICE)
    written = _naive((await _row(env)).last_ok_at)
    assert written is not None

    env.clock[0] += 10
    await second.acquire(CONNECTION, user_email=ALICE)
    assert _naive((await _row(env)).last_ok_at) == written  # another replica wrote a moment ago

    env.clock[0] += 61
    await second.acquire(CONNECTION, user_email=ALICE)
    assert _naive((await _row(env)).last_ok_at) == written + timedelta(seconds=71)


async def test_an_obsolete_write_does_not_use_up_the_slot_of_the_current_revision(
    env: _Env,
) -> None:
    await env.manager._persist(CONNECTION, 99, "unreachable")  # a client of an older revision
    assert (await _row(env)).last_error_code is None

    await env.manager._persist(CONNECTION, 1, "unreachable")

    assert (await _row(env)).last_error_code == "unreachable"
