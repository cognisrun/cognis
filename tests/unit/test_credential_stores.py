"""Vault connections: ownership, validation, revisions, links and the credential they reference."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy import schema as sa_schema
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.credential_grants import grant_credential_to_agent
from cognis.core.credential_stores import (
    CredentialStoreError,
    CredentialStoreService,
)
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.store import credential_store_locks
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import (
    Agent,
    Base,
    ChannelAccountRow,
    CredentialRow,
    CredentialStoreConnectionRow,
)
from cognis.store.queries import create_agent, create_user, get_agent

ALICE = "alice@example.org"
BOB = "bob@example.org"
ACCOUNT = {
    "email": "vault-owner@example.org",
    "client_id": "user.0000",
    "client_secret": "client-secret-value",
    "master_password": "master-password-value",
}


class _Source:
    """Stands in for the running vault source; only the field names of a link are asked."""

    async def field_names(self, external_ref: Any, *, user_email: str) -> list[str]:
        return ["password"]


class _Env(SimpleNamespace):
    provider: EncryptedDBCredentialsProvider
    service: CredentialStoreService
    factory: Any


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def env(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[_Env]:
    admin = None
    schema = f"credential_stores_{uuid.uuid4().hex}"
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
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'stores.db'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        key_path = tmp_path / "key"
        key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
        provider = EncryptedDBCredentialsProvider(
            factory,
            str(key_path),
            external_sources={"vaultwarden": _Source()},  # type: ignore[dict-item]
        )
        async with factory() as session:
            await create_user(session, email=ALICE, name="Alice", password_hash="h", role="user")
            await create_user(session, email=BOB, name="Bob", password_hash="h", role="admin")
            for agent_id, owner in (("a-1", ALICE), ("a-2", ALICE), ("b-1", BOB)):
                await create_agent(session, agent_id=agent_id, owner_email=owner, name=agent_id)
            await session.commit()
        yield _Env(provider=provider, service=CredentialStoreService(factory), factory=factory)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema, cascade=True))
            await admin.dispose()


async def _account(env: _Env, credential_id: str = "vault", owner: str = ALICE) -> None:
    await env.provider.upsert_credential(
        credential_id=credential_id,
        user_email=owner,
        kind="bitwarden_account",
        label=f"Account {credential_id}",
        payload=dict(ACCOUNT),
        user_managed=True,
    )


async def _connection(env: _Env, name: str = "Home", owner: str = ALICE, **overrides: Any) -> Any:
    credential_id = overrides.pop("credential_id", "vault")
    if not await env.provider.credential_exists(credential_id, owner):
        await _account(env, credential_id, owner)
    arguments: dict[str, Any] = {"server": "bitwarden_eu", "credential_id": credential_id}
    return await env.service.create(owner, name=name, **{**arguments, **overrides})


async def _link(env: _Env, connection_id: str, credential_id: str, owner: str = ALICE) -> Any:
    return await env.provider.link_external_credential(
        credential_id=credential_id,
        user_email=owner,
        source="vaultwarden",
        external_ref={"connection_id": connection_id, "item_id": f"item-{credential_id}"},
        kind="username_password",
        label=credential_id,
    )


async def _allowed(env: _Env, agent_id: str) -> list[str]:
    async with env.factory() as session:
        agent = await get_agent(session, agent_id)
        assert agent is not None
        return list((agent.permissions or {}).get("allowed_credentials") or [])


async def _code(awaitable: Any) -> str:
    with pytest.raises((CredentialStoreError, CredentialAccessError)) as excinfo:
        await awaitable
    return str(excinfo.value.code)


async def test_create_returns_the_connection_without_any_secret(env: _Env) -> None:
    created = await _connection(env)

    assert created.connection_id.startswith("csc_")
    assert (created.name, created.provider, created.server, created.base_url) == (
        "Home",
        "bitwarden",
        "bitwarden_eu",
        None,
    )
    assert (created.credential_id, created.credential_label) == ("vault", "Account vault")
    assert (created.enabled, created.revision, created.link_count) == (True, 1, 0)
    assert ACCOUNT["master_password"] not in repr(created)
    assert await env.service.list(ALICE) == [created]
    assert await env.service.get(ALICE, created.connection_id) == created


async def test_another_user_cannot_see_or_change_a_connection(env: _Env) -> None:
    created = await _connection(env)
    cid = created.connection_id

    # Bob is an admin: the role adds nothing.
    assert await env.service.list(BOB) == []
    assert await _code(env.service.get(BOB, cid)) == "not_found"
    assert await _code(env.service.update(BOB, cid, name="Mine")) == "not_found"
    assert await _code(env.service.set_enabled(BOB, cid, False)) == "not_found"
    assert await _code(env.service.delete(BOB, cid)) == "not_found"
    assert await _code(env.service.delete(BOB, cid, remove_links=True)) == "not_found"

    assert await env.service.get(ALICE, cid) == created


async def test_create_needs_the_users_own_bitwarden_account_credential(env: _Env) -> None:
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="P", payload={"token": "t"}
    )
    await _account(env, "bobs-vault", BOB)

    for credential_id in ("plain", "missing", "bobs-vault"):
        code = await _code(
            env.service.create(
                ALICE, name=f"N-{credential_id}", server="bitwarden_us", credential_id=credential_id
            )
        )
        assert code == "invalid_credential"
    assert await env.service.list(ALICE) == []


async def test_a_custom_server_needs_a_plain_https_url_and_is_normalized(env: _Env) -> None:
    await _account(env)
    for url in (
        None,
        "http://vault.example.org",
        "vault.example.org",
        "https://user:pw@vault.example.org",
        "https://vault.example.org/?x=1",
        "https://vault.example.org/#frag",
    ):
        with pytest.raises(CredentialStoreError) as excinfo:
            await env.service.create(
                ALICE, name="Own", server="custom", base_url=url, credential_id="vault"
            )
        assert excinfo.value.code == "validation_error"
        assert "pw" not in excinfo.value.message
    created = await env.service.create(
        ALICE,
        name="Own",
        server="custom",
        base_url=" https://vault.example.org/bw/ ",
        credential_id="vault",
    )
    assert created.base_url == "https://vault.example.org/bw"


async def test_hosted_servers_take_no_url_and_unknown_values_are_refused(env: _Env) -> None:
    await _account(env)
    cases: list[dict[str, Any]] = [
        {"server": "bitwarden_us", "base_url": "https://vault.example.org"},
        {"server": "elsewhere"},
        {"server": "bitwarden_us", "provider": "keepass"},
    ]
    for case in cases:
        with pytest.raises(CredentialStoreError) as excinfo:
            await env.service.create(ALICE, name="X", credential_id="vault", **case)
        assert excinfo.value.code == "validation_error"
    for name in ("", "  ", "x" * 81, "bad\nname"):
        with pytest.raises(CredentialStoreError):
            await env.service.create(ALICE, name=name, credential_id="vault", server="custom")


async def test_names_are_unique_per_user(env: _Env) -> None:
    first = await _connection(env, "Home")
    assert await _code(_connection(env, "Home")) == "name_conflict"
    other = await _connection(env, "Work")
    assert await _code(env.service.update(ALICE, other.connection_id, name="Home")) == (
        "name_conflict"
    )
    # Bob can reuse the name.
    assert (await _connection(env, "Home", owner=BOB, credential_id="bobs")).name == "Home"
    assert [c.name for c in await env.service.list(ALICE)] == ["Home", "Work"]
    assert (await env.service.get(ALICE, first.connection_id)).revision == 1


async def test_every_change_increments_the_revision_and_a_noop_does_not(env: _Env) -> None:
    created = await _connection(env)
    cid = created.connection_id
    await _account(env, "second")

    renamed = await env.service.update(ALICE, cid, name="Renamed")
    assert (renamed.name, renamed.revision) == ("Renamed", 2)
    moved = await env.service.update(ALICE, cid, credential_id="second")
    assert (moved.credential_id, moved.revision) == ("second", 3)
    custom = await env.service.update(
        ALICE, cid, server="custom", base_url="https://vault.example.org"
    )
    assert (custom.server, custom.base_url, custom.revision) == (
        "custom",
        "https://vault.example.org",
        4,
    )
    hosted = await env.service.update(ALICE, cid, server="bitwarden_us")
    assert (hosted.server, hosted.base_url, hosted.revision) == ("bitwarden_us", None, 5)
    disabled = await env.service.set_enabled(ALICE, cid, False)
    assert (disabled.enabled, disabled.revision) == (False, 6)
    # Nothing changed: same revision.
    assert (await env.service.set_enabled(ALICE, cid, False)).revision == 6
    assert (await env.service.update(ALICE, cid, name="Renamed")).revision == 6
    assert (await env.service.set_enabled(ALICE, cid, True)).revision == 7


async def test_update_validates_like_create(env: _Env) -> None:
    created = await _connection(env)
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="P", payload={"token": "t"}
    )
    cid = created.connection_id
    assert await _code(env.service.update(ALICE, cid, credential_id="plain")) == (
        "invalid_credential"
    )
    assert await _code(env.service.update(ALICE, cid, server="custom")) == "validation_error"
    assert await _code(env.service.update(ALICE, cid, base_url="http://x.example.org")) == (
        "validation_error"
    )
    assert (await env.service.get(ALICE, cid)).revision == 1


async def test_delete_without_links_removes_the_connection(env: _Env) -> None:
    created = await _connection(env)
    await env.service.delete(ALICE, created.connection_id)
    assert await env.service.list(ALICE) == []
    # The account credential stays: only the connection went.
    assert await env.provider.credential_exists("vault", ALICE)


async def _seed_links(env: _Env) -> Any:
    home = await _connection(env, "Home")
    work = await _connection(env, "Work", credential_id="vault-2")
    await _link(env, home.connection_id, "mail")
    await _link(env, home.connection_id, "bank")
    await _link(env, work.connection_id, "work-mail")
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="Plain", payload={"token": "t"}
    )
    async with env.factory() as session:
        for agent_id, ids in (
            ("a-1", ("mail", "plain", "work-mail")),
            ("a-2", ("bank", "mail")),
        ):
            for credential_id in ids:
                await grant_credential_to_agent(
                    session, agent_id=agent_id, credential_id=credential_id, owner_email=ALICE
                )
        await session.commit()
    return home, work


async def test_a_connection_with_links_is_not_deleted_without_remove_links(env: _Env) -> None:
    home, _ = await _seed_links(env)
    assert (await env.service.get(ALICE, home.connection_id)).link_count == 2

    with pytest.raises(CredentialStoreError) as excinfo:
        await env.service.delete(ALICE, home.connection_id)

    assert excinfo.value.code == "credential_store_has_links"
    assert excinfo.value.details == {"link_count": 2}
    assert (await env.service.get(ALICE, home.connection_id)).link_count == 2
    assert await _allowed(env, "a-1") == ["mail", "plain", "work-mail"]


async def test_remove_links_deletes_links_and_grants_and_nothing_else(env: _Env) -> None:
    home, work = await _seed_links(env)

    await env.service.delete(ALICE, home.connection_id, remove_links=True)

    assert [c.connection_id for c in await env.service.list(ALICE)] == [work.connection_id]
    remaining = {row.credential_id for row in await env.provider.list_credentials(ALICE)}
    assert remaining == {"vault", "vault-2", "plain", "work-mail"}
    assert await _allowed(env, "a-1") == ["plain", "work-mail"]
    assert await _allowed(env, "a-2") == []
    assert (await env.service.get(ALICE, work.connection_id)).link_count == 1


async def test_deleting_the_referenced_account_is_refused_with_the_connection_names(
    env: _Env,
) -> None:
    created = await _connection(env, "Home")
    await _connection(env, "Work", credential_id="vault")

    with pytest.raises(CredentialAccessError) as deleted:
        await env.provider.delete_credential("vault", ALICE)
    assert deleted.value.code == "credential_in_use_by_store"
    assert "Home" in deleted.value.message and "Work" in deleted.value.message
    with pytest.raises(CredentialAccessError) as revoked:
        await env.provider.revoke_credential("vault", ALICE)
    assert revoked.value.code == "credential_in_use_by_store"
    with pytest.raises(CredentialAccessError) as changed:
        await env.provider.upsert_credential(
            credential_id="vault",
            user_email=ALICE,
            kind="token",
            label="Now a token",
            payload={"token": "t"},
            user_managed=True,
        )
    assert changed.value.code == "credential_kind_change_not_allowed"
    assert (await env.provider.get_credential("vault", ALICE)).status == "active"  # type: ignore[union-attr]

    # A new version of the same kind is fine, and the credential is free after the connections go.
    await _account(env, "vault")
    for connection in await env.service.list(ALICE):
        await env.service.delete(ALICE, connection.connection_id)
    assert created.connection_id
    assert await env.provider.delete_credential("vault", ALICE)


async def test_the_database_refuses_deleting_a_referenced_credential(env: _Env) -> None:
    """The composite key is the last line of defence behind the service checks."""

    await _connection(env)
    with pytest.raises(IntegrityError):
        async with env.factory() as session, session.begin():
            await session.execute(
                delete(CredentialRow).where(CredentialRow.credential_id == "vault")
            )
    # And a connection cannot point at another user's credential: Bob has no "vault".
    with pytest.raises(IntegrityError):
        async with env.factory() as session, session.begin():
            session.add(
                CredentialStoreConnectionRow(
                    connection_id="csc_forged",
                    user_email=BOB,
                    name="Forged",
                    provider="bitwarden",
                    server="bitwarden_us",
                    credential_id="vault",
                )
            )


async def test_linking_needs_the_users_own_enabled_connection(env: _Env) -> None:
    home = await _connection(env, "Home")
    bobs = await _connection(env, "Bobs", owner=BOB, credential_id="bobs")

    linked = await _link(env, home.connection_id, "mail")
    assert linked.source == "vaultwarden"

    assert await _code(_link(env, "csc_missing", "x")) == "credential_source_not_allowed"
    assert await _code(_link(env, bobs.connection_id, "y")) == "credential_source_not_allowed"
    await env.service.set_enabled(ALICE, home.connection_id, False)
    assert await _code(_link(env, home.connection_id, "z")) == "credential_source_disabled"
    with pytest.raises(CredentialAccessError):
        await env.provider.require_store_connection(ALICE, home.connection_id)
    await env.service.set_enabled(ALICE, home.connection_id, True)
    await env.provider.require_store_connection(ALICE, home.connection_id)

    async with env.factory() as session:
        rows = (
            (
                await session.execute(
                    select(CredentialRow.credential_id).where(CredentialRow.source == "vaultwarden")
                )
            )
            .scalars()
            .all()
        )
    assert list(rows) == ["mail"]


# -- concurrency: the first statement of each side is a write on the shared row -------------


class _Pause:
    """Holds the first caller of a lock helper right after it took the lock.

    The second caller then has to wait on the same row (PostgreSQL) or on the database write
    lock (SQLite), which the test observes before it releases the first one.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self._armed = True
        original = getattr(credential_store_locks, name)

        async def paused(*args: Any, **kwargs: Any) -> bool:
            locked: bool = await original(*args, **kwargs)
            if self._armed:
                self._armed = False
                self.entered.set()
                await self.release.wait()
            return locked

        monkeypatch.setattr(credential_store_locks, name, paused)

    async def race(self, first: Any, second: Any) -> tuple[Any, Any]:
        """Run ``first`` until it holds its lock, start ``second``, release ``first``."""

        task_first = asyncio.create_task(first)
        await asyncio.wait_for(self.entered.wait(), 30)
        task_second = asyncio.create_task(second)
        await asyncio.sleep(0.5)
        assert not task_second.done(), "the second writer did not wait for the first"
        self.release.set()
        results = await asyncio.wait_for(
            asyncio.gather(task_first, task_second, return_exceptions=True), 30
        )
        return results[0], results[1]


async def _link_rows_and_connections(env: _Env) -> tuple[list[str], list[str]]:
    async with env.factory() as session:
        links = (
            await session.execute(
                select(CredentialRow.credential_id).where(CredentialRow.source == "vaultwarden")
            )
        ).scalars()
        connections = (
            await session.execute(select(CredentialStoreConnectionRow.connection_id))
        ).scalars()
        return sorted(links), sorted(connections)


async def test_a_link_that_wins_makes_the_delete_report_its_links(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = await _connection(env)
    pause = _Pause(monkeypatch, "lock_connection")

    linked, deleted = await pause.race(
        _link(env, home.connection_id, "mail"), env.service.delete(ALICE, home.connection_id)
    )

    assert linked.credential_id == "mail"
    assert isinstance(deleted, CredentialStoreError)
    assert (deleted.code, deleted.details) == ("credential_store_has_links", {"link_count": 1})
    assert await _link_rows_and_connections(env) == (["mail"], [home.connection_id])


async def test_a_delete_that_wins_makes_the_link_fail(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = await _connection(env)
    pause = _Pause(monkeypatch, "lock_connection")

    deleted, linked = await pause.race(
        env.service.delete(ALICE, home.connection_id), _link(env, home.connection_id, "mail")
    )

    assert deleted is None
    assert isinstance(linked, CredentialAccessError)
    assert linked.code == "credential_source_not_allowed"
    # Never a link that points at a deleted connection.
    assert await _link_rows_and_connections(env) == ([], [])


async def test_a_connection_created_first_makes_the_revoke_conflict(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _account(env)
    pause = _Pause(monkeypatch, "lock_credential")

    created, revoked = await pause.race(
        env.service.create(ALICE, name="Home", server="bitwarden_eu", credential_id="vault"),
        env.provider.revoke_credential("vault", ALICE),
    )

    assert created.credential_id == "vault"
    assert isinstance(revoked, CredentialAccessError)
    assert revoked.code == "credential_in_use_by_store"
    assert (await env.provider.get_credential("vault", ALICE)).status == "active"  # type: ignore[union-attr]


async def test_a_revoke_that_wins_makes_the_connection_fail(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _account(env)
    pause = _Pause(monkeypatch, "lock_credential")

    revoked, created = await pause.race(
        env.provider.revoke_credential("vault", ALICE),
        env.service.create(ALICE, name="Home", server="bitwarden_eu", credential_id="vault"),
    )

    assert revoked is True
    assert isinstance(created, CredentialStoreError)
    assert created.code == "credential_inactive"
    assert await env.service.list(ALICE) == []


async def test_a_connection_created_first_makes_the_delete_conflict(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _account(env)
    pause = _Pause(monkeypatch, "lock_credential")

    created, deleted = await pause.race(
        env.service.create(ALICE, name="Home", server="bitwarden_eu", credential_id="vault"),
        env.provider.delete_credential("vault", ALICE),
    )

    assert created.credential_id == "vault"
    assert isinstance(deleted, CredentialAccessError)
    assert deleted.code == "credential_in_use_by_store"
    assert await env.provider.credential_exists("vault", ALICE)


async def test_a_delete_that_wins_makes_the_connection_fail(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _account(env)
    pause = _Pause(monkeypatch, "lock_credential")

    deleted, created = await pause.race(
        env.provider.delete_credential("vault", ALICE),
        env.service.create(ALICE, name="Home", server="bitwarden_eu", credential_id="vault"),
    )

    assert deleted is True
    assert isinstance(created, CredentialStoreError)
    assert created.code == "invalid_credential"
    assert await env.service.list(ALICE) == []


# --- operators ---------------------------------------------------------------------------------


async def _operator_rows(env: _Env, connection_id: str) -> list[tuple[str, str, str]]:
    from cognis.store.models import CredentialStoreOperatorRow

    async with env.factory() as session:
        rows = await session.execute(
            select(
                CredentialStoreOperatorRow.agent_id,
                CredentialStoreOperatorRow.mode,
                CredentialStoreOperatorRow.created_by,
            )
            .where(CredentialStoreOperatorRow.connection_id == connection_id)
            .order_by(CredentialStoreOperatorRow.agent_id)
        )
        return [tuple(row) for row in rows.all()]  # type: ignore[misc]


async def test_operator_crud_over_the_service_and_the_connection_projection(env: _Env) -> None:
    connection = await _connection(env)
    assert connection.operators == ()

    operators = await env.service.set_operator(ALICE, connection.connection_id, "a-1", "read")
    assert [(o.agent_id, o.mode) for o in operators] == [("a-1", "read")]
    # Setting it again is the same row, not a conflict.
    await env.service.set_operator(ALICE, connection.connection_id, "a-1", "read")
    await env.service.set_operator(ALICE, connection.connection_id, "a-2", "read")
    listed = await env.service.list_operators(ALICE, connection.connection_id)
    assert [o.agent_id for o in listed] == ["a-1", "a-2"]
    assert await _operator_rows(env, connection.connection_id) == [
        ("a-1", "read", ALICE),
        ("a-2", "read", ALICE),
    ]
    got = await env.service.get(ALICE, connection.connection_id)
    assert [(o.agent_id, o.mode) for o in got.operators] == [("a-1", "read"), ("a-2", "read")]
    assert (await env.service.list(ALICE))[0].operators == got.operators

    remaining = await env.service.remove_operator(ALICE, connection.connection_id, "a-1")
    assert [o.agent_id for o in remaining] == ["a-2"]
    assert await _code(env.service.remove_operator(ALICE, connection.connection_id, "a-1")) == (
        "not_found"
    )


async def test_an_operator_must_be_an_agent_of_the_connection_owner(env: _Env) -> None:
    connection = await _connection(env)
    cid = connection.connection_id
    # Bob's agent is foreign to Alice (a shared agent is too: its owner is not Alice).
    assert await _code(env.service.set_operator(ALICE, cid, "b-1", "read")) == (
        "credential_store_operator_not_allowed"
    )
    # A missing agent is refused the same way, so existence is not revealed.
    assert await _code(env.service.set_operator(ALICE, cid, "missing", "read")) == (
        "credential_store_operator_not_allowed"
    )
    assert await _operator_rows(env, cid) == []


async def test_only_the_read_mode_is_accepted(env: _Env) -> None:
    connection = await _connection(env)
    cid = connection.connection_id
    assert await _code(env.service.set_operator(ALICE, cid, "a-1", "read_write")) == (
        "credential_store_mode_not_supported"
    )
    assert await _code(env.service.set_operator(ALICE, cid, "a-1", "admin")) == "validation_error"
    assert (
        await _code(
            env.service.create(
                ALICE,
                name="Other",
                credential_id="vault",
                server="bitwarden_eu",
                operators=[("a-1", "read_write")],
            )
        )
        == "credential_store_mode_not_supported"
    )
    assert await _operator_rows(env, cid) == []
    assert [c.name for c in await env.service.list(ALICE)] == ["Home"]


async def test_operators_of_another_users_connection_are_not_found(env: _Env) -> None:
    connection = await _connection(env)
    cid = connection.connection_id
    for call in (
        env.service.list_operators(BOB, cid),
        env.service.set_operator(BOB, cid, "b-1", "read"),
        env.service.remove_operator(BOB, cid, "b-1"),
    ):
        assert await _code(call) == "not_found"
    assert await _operator_rows(env, cid) == []


async def test_a_connection_is_created_with_its_operators_in_one_transaction(env: _Env) -> None:
    await _account(env)
    created = await env.service.create(
        ALICE,
        name="Home",
        credential_id="vault",
        server="bitwarden_eu",
        operators=[("a-2", "read"), ("a-1", "read")],
    )
    assert [(o.agent_id, o.mode) for o in created.operators] == [("a-1", "read"), ("a-2", "read")]

    # A refused operator rolls the whole connection back.
    assert (
        await _code(
            env.service.create(
                ALICE,
                name="Second",
                credential_id="vault",
                server="bitwarden_eu",
                operators=[("a-1", "read"), ("b-1", "read")],
            )
        )
        == "credential_store_operator_not_allowed"
    )
    assert [c.name for c in await env.service.list(ALICE)] == ["Home"]


async def test_operators_go_with_their_connection_or_their_agent(env: _Env) -> None:
    first = await _connection(env, "First")
    second = await _connection(env, "Second")
    for connection in (first, second):
        for agent_id in ("a-1", "a-2"):
            await env.service.set_operator(ALICE, connection.connection_id, agent_id, "read")

    await env.service.delete(ALICE, first.connection_id)
    assert await _operator_rows(env, first.connection_id) == []
    assert len(await _operator_rows(env, second.connection_id)) == 2

    async with env.factory() as session, session.begin():
        # A new agent comes with its default channel account, which has no cascade.
        await session.execute(delete(ChannelAccountRow).where(ChannelAccountRow.agent_id == "a-1"))
        await session.execute(delete(Agent).where(Agent.agent_id == "a-1"))
    assert [row[0] for row in await _operator_rows(env, second.connection_id)] == ["a-2"]


async def test_removing_an_operator_keeps_its_links_and_their_grants(env: _Env) -> None:
    connection = await _connection(env)
    cid = connection.connection_id
    await env.service.set_operator(ALICE, cid, "a-1", "read")
    await _link(env, cid, "mail")
    async with env.factory() as session, session.begin():
        await grant_credential_to_agent(
            session, agent_id="a-1", credential_id="mail", owner_email=ALICE
        )

    await env.service.remove_operator(ALICE, cid, "a-1")
    assert await _allowed(env, "a-1") == ["mail"]
    assert (await env.service.get(ALICE, cid)).link_count == 1
