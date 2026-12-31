"""Credentials linked to Vaultwarden: resolution, listing, write protection and linking."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.bootstrap import bootstrap_runtime
from cognis.config import load_config
from cognis.core.agent_loop import PauseWaiter
from cognis.core.credential_link import link_metadata
from cognis.core.notification_resolution import (
    build_auth_challenge_resolution_data,
    resolve_credential_notification,
)
from cognis.core.notifications import NotificationService
from cognis.core.tool_router import ToolRouter
from cognis.login_binding import UnreadableSiteError, login_bindings
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import CredentialAccessError
from cognis.models.tool import ToolCall
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.credentials.external import (
    UnknownExternalConnectionError,
    VaultwardenCredentialSource,
)
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAmbiguousFieldError,
    VaultwardenAuthError,
    VaultwardenCryptoError,
    VaultwardenError,
    VaultwardenFieldNotFoundError,
    VaultwardenFieldNotPermittedError,
    VaultwardenItemNotFoundError,
    VaultwardenKeysChangedError,
    VaultwardenLockedError,
    VaultwardenProtocolError,
    VaultwardenSnapshotExpiredError,
    VaultwardenTotpError,
    VaultwardenUnavailableError,
)
from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
from cognis.security import create_password_hasher
from cognis.store.models import CredentialRow, CredentialStoreConnectionRow
from tests.unit.store_connections import add_store_connection
from tests.unit.vaultwarden_fake import COLLECTION_ID, COLLECTION_NAME, FakeServer

OWNER = "alice@example.org"
SECRET = "linked-secret-value-7c1d"
SECRET_MARKER = "never-in-a-message-5e2f"


class _TrackedSession:
    def __init__(self, inner: Any, factory: _TrackedFactory) -> None:
        self._inner = inner
        self._factory = factory

    async def __aenter__(self) -> Any:
        session = await self._inner.__aenter__()
        self._factory.open_sessions += 1
        commit = session.commit
        flush = session.flush
        factory = self._factory

        async def run_hook() -> None:
            hook, factory.before_commit = factory.before_commit, None
            if hook is not None:
                await hook()  # a competing writer lands between this session's read and write

        async def commit_with_hook() -> None:
            await run_hook()
            await commit()

        async def flush_with_hook(*args: Any, **kwargs: Any) -> None:
            # The write of a fenced upsert is flushed inside the caller's transaction.
            await run_hook()
            await flush(*args, **kwargs)

        session.commit = commit_with_hook
        session.flush = flush_with_hook
        return session

    async def __aexit__(self, *exc_info: Any) -> Any:
        self._factory.open_sessions -= 1
        return await self._inner.__aexit__(*exc_info)


class _TrackedFactory:
    """A session factory that counts the sessions currently open."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.open_sessions = 0
        self.before_commit: Callable[[], Awaitable[None]] | None = None

    def __call__(self) -> _TrackedSession:
        return _TrackedSession(self._inner(), self)


class _RecordingSource:
    """Wraps a source; fails when a database session is open during a call."""

    def __init__(self, inner: Any, factory: _TrackedFactory) -> None:
        self.inner = inner
        self.factory = factory
        self.calls: list[tuple[str, str]] = []
        # Parallel resolves legitimately hold each other's sessions open.
        self.enforce_closed_sessions = True

    async def resolve(
        self,
        external_ref: Any,
        field: str,
        *,
        user_email: str,
        confirm: Any = None,
        known_revision: Any = None,
    ) -> Any:
        assert not self.enforce_closed_sessions or self.factory.open_sessions == 0, (
            "a DB session is open during the source call"
        )
        self.calls.append(("resolve", field))
        return await self.inner.resolve(
            external_ref,
            field,
            user_email=user_email,
            confirm=confirm,
            known_revision=known_revision,
        )

    def record_use(self, external_ref: Any, *, user_email: str) -> None:
        self.inner.record_use(external_ref, user_email=user_email)

    async def field_names(self, external_ref: Any, *, user_email: str) -> list[str]:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        self.calls.append(("field_names", ""))
        return await self.inner.field_names(external_ref, user_email=user_email)

    async def connection_ids(self, *, user_email: str) -> list[str]:
        return await self.inner.connection_ids(user_email=user_email)

    async def browse(self, *, user_email: str, connection_id: str) -> tuple[list[Any], list[Any]]:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        self.calls.append(("browse", connection_id))
        return await self.inner.browse(user_email=user_email, connection_id=connection_id)

    async def get_item(
        self, external_ref: Any, *, user_email: str, allow_stale: bool = False
    ) -> Any:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        return await self.inner.get_item(
            external_ref, user_email=user_email, allow_stale=allow_stale
        )

    async def create_item(self, item: Any, **kwargs: Any) -> Any:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        return await self.inner.create_item(item, **kwargs)

    async def update_item(self, external_ref: Any, changes: Any, **kwargs: Any) -> Any:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        return await self.inner.update_item(external_ref, changes, **kwargs)

    async def trash_item(self, external_ref: Any, **kwargs: Any) -> None:
        assert self.factory.open_sessions == 0, "a DB session is open during the source call"
        await self.inner.trash_item(external_ref, **kwargs)

    def health(self) -> list[Any]:
        return self.inner.health()


class _FailingSource:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    async def resolve(
        self,
        external_ref: Any,
        field: str,
        *,
        user_email: str,
        confirm: Any = None,
        known_revision: Any = None,
    ) -> Any:
        self.calls += 1
        raise self.error

    async def field_names(self, external_ref: Any, *, user_email: str) -> list[str]:
        self.calls += 1
        raise self.error

    async def connection_ids(self, *, user_email: str) -> list[str]:
        return ["home"]

    async def browse(self, *, user_email: str, connection_id: str) -> tuple[list[Any], list[Any]]:
        self.calls += 1
        raise self.error

    async def get_item(
        self, external_ref: Any, *, user_email: str, allow_stale: bool = False
    ) -> Any:
        self.calls += 1
        raise self.error

    def health(self) -> list[Any]:
        return []


class _Env(SimpleNamespace):
    provider: EncryptedDBCredentialsProvider
    server: FakeServer
    source: _RecordingSource
    session_factory: Any
    tracked: _TrackedFactory
    item_id: str
    clock: list[float]
    key_path: str
    client: Any
    connections: VaultwardenConnections
    service: NotificationService


def _agent(*allowed: str, agent_id: str = "agent-1") -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        owner_email=OWNER,
        name="Agent",
        permissions=AgentPermissions(allowed_credentials=list(allowed)),
    )


@pytest.fixture
def backend() -> str:
    """The database of ``env``; a test overrides it with ``parametrize("backend", ...)``."""

    return "sqlite"


@pytest_asyncio.fixture
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, backend: str) -> AsyncIterator[_Env]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    admin = None
    database = f"linked_{uuid.uuid4().hex}"
    if backend == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        base = make_url(url).set(drivername="postgresql+asyncpg")
        admin = create_async_engine(base, isolation_level="AUTOCOMMIT")
        async with admin.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{database}"'))
        monkeypatch.setenv(
            "DATABASE_URL", base.set(database=database).render_as_string(hide_password=False)
        )
    config = load_config()
    hasher = create_password_hasher()
    _, engine, session_factory, _ = await bootstrap_runtime(config, hasher)
    from cognis.store.queries import create_agent, create_user

    async with session_factory() as session:
        await create_user(
            session,
            email=OWNER,
            name="Alice",
            password_hash=hasher.hash("password123"),
            role="user",
        )
        await create_agent(session, agent_id="agent-1", owner_email=OWNER, name="Agent 1")
        await session.commit()
    service = NotificationService(
        session_factory,
        PauseWaiter(),
        SimpleNamespace(publish=AsyncMock()),
        SimpleNamespace(guardrails=SimpleNamespace(submit_decision=AsyncMock())),
    )

    server = FakeServer()
    item_id = server.add(
        server.item_key_cipher(
            name="Mail",
            login={"username": "alice", "password": SECRET},
            fields=[("api key", "custom-field-value", 1)],
        )
    )
    clock = [1000.0]
    tracked = _TrackedFactory(session_factory)
    provider = EncryptedDBCredentialsProvider(
        tracked,  # type: ignore[arg-type]
        str(config.secrets_key_path),
    )
    connections = VaultwardenConnections(
        session_factory=session_factory,
        read_account=provider.read_owner_credential,
        replica_id="unit-replica",
        clock=lambda: clock[0],
        sleep=lambda _: asyncio.sleep(3600),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(server.handler)
        ),
        flush_delay=0.0,
    )
    recording = _RecordingSource(VaultwardenCredentialSource(connections), tracked)
    provider.register_external_source("vaultwarden", recording)
    await add_store_connection(provider, session_factory, OWNER, "home")
    # Unlock now and let the freshness throttle lapse, so the first resolve of a test checks.
    client = (await connections.acquire("home", user_email=OWNER)).client
    clock[0] += 31
    try:
        yield _Env(
            provider=provider,
            server=server,
            source=recording,
            session_factory=session_factory,
            tracked=tracked,
            item_id=item_id,
            clock=clock,
            key_path=str(config.secrets_key_path),
            client=client,
            connections=connections,
            service=service,
        )
    finally:
        await connections.aclose()
        await engine.dispose()
        if admin is not None:
            async with admin.connect() as connection:
                await connection.execute(text(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)'))
            await admin.dispose()


async def _link(env: _Env, credential_id: str = "mail", **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "credential_id": credential_id,
        "user_email": OWNER,
        "source": "vaultwarden",
        "external_ref": {"connection_id": "home", "item_id": env.item_id},
        "kind": "username_password",
        "label": "Mail",
    }
    return await env.provider.link_external_credential(**{**arguments, **overrides})


async def _approve(
    env: _Env, notification: Any, decision: str = "approve", **kwargs: Any
) -> dict[str, Any]:
    """Resolve a credential request through its single owner; return the recorded safe data.

    A rejected resolution raises ``ValueError`` as the transports see it.
    """

    stored = await env.service.get(notification.notification_id)
    if stored is None:
        stored = await env.service.create(
            notification_id=notification.notification_id,
            notification_type="credential_request",
            user_email=OWNER,
            conversation_id="conv-1",
            payload=dict(notification.payload),
        )
    await resolve_credential_notification(
        service=env.service,
        notification=stored,
        decision=decision,
        user_email=OWNER,
        credentials_provider=env.provider,
        **kwargs,
    )
    resolved = await env.service.get(notification.notification_id)
    assert resolved is not None
    recorded = resolved.resolution or {}
    return {
        key: value
        for key, value in recorded.items()
        if key not in {"decision", "state", "claim_token"}
    }


async def _row(env: _Env, credential_id: str = "mail") -> CredentialRow:
    async with env.session_factory() as session:
        result = await session.execute(
            select(CredentialRow).where(CredentialRow.credential_id == credential_id)
        )
        row = result.scalar_one()
        session.expunge(row)
        return row


async def _update_row(env: _Env, credential_id: str, **values: Any) -> None:
    async with env.session_factory() as session:
        await session.execute(
            update(CredentialRow)
            .where(CredentialRow.credential_id == credential_id)
            .values(**values)
        )
        await session.commit()


def _chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


# -- resolution -------------------------------------------------------------------------


async def test_linked_row_resolves_the_value_the_fake_server_encrypted(env: _Env) -> None:
    await _link(env)

    password = await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    custom = await env.provider.resolve_ref(
        "$credential:mail.fields.api key", agent=_agent("mail"), user_email=OWNER
    )

    assert password.value == SECRET
    assert password.credential_id == "mail"
    assert password.field == "password"
    assert password.version == 1
    assert password.instance_id == (await _row(env)).row_id
    assert custom.value == "custom-field-value"
    assert env.tracked.open_sessions == 0


async def test_the_database_session_is_closed_before_the_source_is_called(env: _Env) -> None:
    await _link(env)

    await env.provider.resolve_ref(
        "$credential:mail.username", agent=_agent("mail"), user_email=OWNER
    )

    # The recording source asserts that no session is open whenever it is called.
    assert ("resolve", "username") in env.source.calls


async def test_a_missing_grant_is_refused_and_the_source_is_not_called(env: _Env) -> None:
    await _link(env)

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent(), user_email=OWNER
        )

    assert excinfo.value.code == "credential_not_allowed"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_another_agents_scoped_row_is_refused_without_calling_the_source(env: _Env) -> None:
    await _link(env, scope="agent", agent_id="agent-1")

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail", agent_id="agent-2"), user_email=OWNER
        )

    assert excinfo.value.code == "credential_not_allowed"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_another_owner_cannot_resolve_the_row(env: _Env) -> None:
    await _link(env)

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email="bob@example.org"
        )

    assert excinfo.value.code == "credential_not_found"


async def test_a_revoked_row_is_not_resolved_and_the_source_is_not_called(env: _Env) -> None:
    await _link(env)
    assert await env.provider.revoke_credential("mail", OWNER) is True

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )

    assert excinfo.value.code == "credential_inactive"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_an_expired_row_is_not_resolved_and_the_source_is_not_called(env: _Env) -> None:
    await _link(env)
    await _update_row(env, "mail", expires_at=datetime.now(UTC) - timedelta(minutes=1))

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )

    assert excinfo.value.code == "credential_expired"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_ephemeral_metadata_does_not_bypass_the_grant_of_a_linked_row(env: _Env) -> None:
    await _link(env)
    await _update_row(env, "mail", metadata_json={"ephemeral": True})

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent(), user_email=OWNER
        )

    assert excinfo.value.code == "credential_not_allowed"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_a_ref_without_a_field_is_refused_for_a_linked_row(env: _Env) -> None:
    await _link(env)

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref("$credential:mail", agent=_agent("mail"), user_email=OWNER)

    assert excinfo.value.code == "credential_field_required"
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


async def test_missing_item_field_and_hidden_password_map_to_their_codes(env: _Env) -> None:
    await _link(env, "gone", external_ref={"connection_id": "home", "item_id": "no-such-item"})
    await _link(env)
    hidden = env.server.add(
        env.server.item_key_cipher(login={"password": SECRET}, view_password=False)
    )
    env.server.revision += 1
    await _link(env, "hidden", external_ref={"connection_id": "home", "item_id": hidden})
    # Pick up the item added after the client was unlocked.
    env.clock[0] += 31

    async def code(ref: str, *granted: str) -> str:
        with pytest.raises(CredentialAccessError) as excinfo:
            await env.provider.resolve_ref(ref, agent=_agent(*granted), user_email=OWNER)
        assert SECRET not in excinfo.value.message
        return excinfo.value.code

    assert await code("$credential:gone.password", "gone") == "credential_source_item_missing"
    assert await code("$credential:mail.nonexistent", "mail") == "credential_field_not_found"
    assert await code("$credential:hidden.password", "hidden") == "credential_field_not_allowed"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (VaultwardenUnavailableError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenSnapshotExpiredError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenAuthError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenCryptoError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenProtocolError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenLockedError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenKeysChangedError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenAmbiguousFieldError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenTotpError(SECRET_MARKER), "credential_source_unavailable"),
        (UnknownExternalConnectionError(SECRET_MARKER), "credential_source_unavailable"),
        (VaultwardenItemNotFoundError(SECRET_MARKER), "credential_source_item_missing"),
        (VaultwardenFieldNotFoundError(SECRET_MARKER), "credential_field_not_found"),
        (VaultwardenFieldNotPermittedError(SECRET_MARKER), "credential_field_not_allowed"),
    ],
)
async def test_source_errors_map_to_codes_without_leaking_or_chaining(
    env: _Env, error: Exception, expected: str
) -> None:
    await _link(env)
    env.provider.external_sources["vaultwarden"] = _FailingSource(error)

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )

    assert excinfo.value.code == expected
    assert SECRET_MARKER not in str(excinfo.value)
    assert SECRET_MARKER not in excinfo.value.message
    assert not any(
        isinstance(item, VaultwardenError | UnknownExternalConnectionError)
        for item in _chain(excinfo.value)
    )


async def test_an_unregistered_source_or_an_invalid_stored_ref_is_unavailable(env: _Env) -> None:
    await _link(env)
    await _link(env, "broken")
    await _update_row(env, "broken", external_ref={"connection_id": "home"})
    await _link(env, "other")
    await _update_row(env, "other", source="keepass")

    for credential_id in ("broken", "other"):
        with pytest.raises(CredentialAccessError) as excinfo:
            await env.provider.resolve_ref(
                f"$credential:{credential_id}.password",
                agent=_agent(credential_id),
                user_email=OWNER,
            )
        assert excinfo.value.code == "credential_source_unavailable"


async def test_a_deleted_connection_is_unavailable(env: _Env) -> None:
    await add_store_connection(env.provider, env.session_factory, OWNER, "elsewhere")
    await _link(env, external_ref={"connection_id": "elsewhere", "item_id": env.item_id})
    async with env.session_factory() as session:
        await session.execute(
            delete(CredentialStoreConnectionRow).where(
                CredentialStoreConnectionRow.connection_id == "elsewhere"
            )
        )
        await session.commit()

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )

    assert excinfo.value.code == "credential_source_unavailable"


async def test_each_linked_resolution_writes_one_audit_line_without_values(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    await _link(env)
    caplog.set_level(logging.INFO, logger="cognis.providers.credentials.encrypted_db")

    await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    with pytest.raises(CredentialAccessError):
        await env.provider.resolve_ref(
            "$credential:mail.missing", agent=_agent("mail"), user_email=OWNER
        )

    audits = [
        record.extra_data  # type: ignore[attr-defined]
        for record in caplog.records
        if record.getMessage() == "credential: linked credential resolved"
    ]
    assert [(entry["outcome"], entry["credential_id"]) for entry in audits] == [
        ("ok", "mail"),
        ("credential_field_not_found", "mail"),
    ]
    for entry in audits:
        assert entry["source"] == "vaultwarden"
        assert entry["connection_id"] == "home"
        assert entry["agent_id"] == "agent-1"
        assert entry["user_email"] == OWNER
        assert entry["latency_ms"] >= 0
        assert env.item_id not in str(entry)
    everything = " ".join(record.getMessage() + str(vars(record)) for record in caplog.records)
    assert SECRET not in everything


# -- freshness throttle -----------------------------------------------------------------


async def test_freshness_is_checked_at_most_once_per_interval_and_shared_by_parallel_resolves(
    env: _Env,
) -> None:
    import asyncio

    await _link(env)
    env.source.enforce_closed_sessions = False
    baseline = env.server.api_calls

    async def resolve() -> Any:
        return await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )

    await asyncio.gather(*(resolve() for _ in range(5)))
    assert env.server.api_calls == baseline + 1  # one revision-date request

    env.clock[0] += 29
    await resolve()
    assert env.server.api_calls == baseline + 1

    env.clock[0] += 2
    await resolve()
    assert env.server.api_calls == baseline + 2


async def test_a_changed_revision_is_picked_up_by_the_next_check(env: _Env) -> None:
    await _link(env)
    await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    added = env.server.add(env.server.item_key_cipher(login={"password": "second-value"}))
    await _link(env, "second", external_ref={"connection_id": "home", "item_id": added})

    env.clock[0] += 31
    resolved = await env.provider.resolve_ref(
        "$credential:second.password", agent=_agent("second"), user_email=OWNER
    )

    assert resolved.value == "second-value"


# -- sites a value may be sent to -------------------------------------------------------


async def _sites(
    env: _Env, *uris: str, linked_as: dict[str, str] | None = None
) -> list[dict[str, str]]:
    """The sites of a credential linked to an item with ``uris``.

    ``linked_as`` is the metadata of a link made while the item listed something else.
    """

    item_id = env.server.add(
        env.server.item_key_cipher(login={"password": SECRET, "uris": list(uris)})
    )
    env.clock[0] += 31
    item = await env.provider.describe_external_item(
        OWNER, {"connection_id": "home", "item_id": item_id}
    )
    await _link(
        env,
        "web",
        external_ref={"connection_id": "home", "item_id": item_id},
        metadata=link_metadata(item) if linked_as is None else linked_as,
    )
    record = await env.provider.get_credential("web", OWNER)
    assert record is not None
    return await env.provider.site_bindings(record)


async def test_every_website_of_the_item_is_a_site_of_the_linked_credential(env: _Env) -> None:
    assert await _sites(
        env, "https://one.example/login", "http://two.example:8080", "three.example"
    ) == [
        {"domain": "one.example"},
        {"origin": "https://one.example"},
        {"domain": "two.example"},
        {"origin": "http://two.example:8080"},
        {"domain": "three.example"},
    ]


async def test_an_app_of_the_item_is_no_site(env: _Env) -> None:
    # app.example.com could belong to anybody who owns the reversed name.
    assert await _sites(env, "androidapp://com.example.app", "https://bank.example") == [
        {"domain": "bank.example"},
        {"origin": "https://bank.example"},
    ]


@pytest.mark.parametrize(
    "uri", ["androidapp://com.example.app", "localhost", "https://[bank.example", "^https?://[a-z]"]
)
async def test_an_item_that_lists_nothing_readable_never_passes_for_one_without_a_site(
    env: _Env, uri: str
) -> None:
    # Linked while the item listed nothing: the link itself names no site.
    assert await _sites(env, linked_as={}) == []
    assert await env.provider.delete_credential("web", OWNER)
    with pytest.raises(UnreadableSiteError):
        await _sites(env, uri, linked_as={})

    # The value says so too, or it would pass a check made just before the item changed.
    resolved = await env.provider.resolve_ref(
        "$credential:web.password", agent=_agent("web"), user_email=OWNER
    )
    with pytest.raises(UnreadableSiteError):
        login_bindings({}, resolved.linked_websites)


async def test_an_unreadable_address_does_not_hide_a_readable_one(env: _Env) -> None:
    assert await _sites(env, "https://[broken", "bank.example") == [{"domain": "bank.example"}]


async def test_a_credential_stored_again_under_the_same_id_is_another_one(env: _Env) -> None:
    await _sites(env, "https://one.example")
    record = await env.provider.get_credential("web", OWNER)
    assert record is not None
    assert await env.provider.delete_credential("web", OWNER)
    await _sites(env, "https://two.example")

    resolved = await env.provider.resolve_ref(
        "$credential:web.password", agent=_agent("web"), user_email=OWNER
    )

    assert resolved.version == record.version
    assert resolved.instance_id != record.instance_id


async def test_a_website_added_to_or_removed_from_the_item_counts_at_the_next_check(
    env: _Env,
) -> None:
    assert len(await _sites(env, "https://one.example", "https://two.example")) == 4
    record = await env.provider.get_credential("web", OWNER)
    assert record is not None
    cipher = env.server.ciphers[-1]
    cipher["login"]["uris"] = cipher["login"]["uris"][1:]
    env.server.revision += 1
    env.clock[0] += 31
    assert await env.provider.site_bindings(record) == [
        {"domain": "two.example"},
        {"origin": "https://two.example"},
    ]
    # A value names the websites of the very item it came from.
    resolved = await env.provider.resolve_ref(
        "$credential:web.password", agent=_agent("web"), user_email=OWNER
    )
    assert (resolved.value, resolved.linked_websites) == (SECRET, ("https://two.example",))

    # Without any website the site of the link stays: never a value for every page.
    cipher["login"]["uris"] = []
    env.server.revision += 1
    env.clock[0] += 31
    assert await env.provider.site_bindings(record) == [
        {"domain": "one.example"},
        {"origin": "https://one.example"},
    ]


async def test_the_sites_come_from_the_same_older_snapshot_as_the_value_in_an_outage(
    env: _Env,
) -> None:
    expected = await _sites(env, "https://one.example", "https://two.example")
    record = await env.provider.get_credential("web", OWNER)
    assert record is not None
    env.clock[0] += 31
    env.server.online = False

    resolved = await env.provider.resolve_ref(
        "$credential:web.password", agent=_agent("web"), user_email=OWNER
    )

    assert resolved.value == SECRET
    assert await env.provider.site_bindings(record) == expected


async def test_the_sites_of_an_unreadable_item_are_an_error_not_an_empty_list(env: _Env) -> None:
    await _link(env, metadata={"domain": "one.example"})
    record = await env.provider.get_credential("mail", OWNER)
    assert record is not None
    env.provider.register_external_source(
        "vaultwarden", _FailingSource(VaultwardenItemNotFoundError("gone"))
    )

    with pytest.raises(CredentialAccessError) as caught:
        await env.provider.site_bindings(record)

    assert caught.value.code == "credential_source_item_missing"


# -- listing and reading ----------------------------------------------------------------


async def test_listing_reports_field_names_and_source_without_the_network_or_values(
    env: _Env,
) -> None:
    await _link(env)
    await env.provider.upsert_credential(
        credential_id="builtin",
        user_email=OWNER,
        kind="token",
        label="Builtin",
        payload={"token": "x"},
    )
    env.server.online = False  # field names come from the snapshot only
    baseline = env.server.api_calls

    records = {
        record.credential_id: record for record in await env.provider.list_credentials(OWNER)
    }
    fetched = await env.provider.get_credential("mail", OWNER)

    assert records["mail"].source == "vaultwarden"
    assert records["mail"].field_names == ["fields.api key", "password", "username"]
    assert fetched is not None and fetched.field_names == records["mail"].field_names
    assert records["builtin"].source == "builtin"
    assert records["builtin"].field_names == ["token"]
    assert env.server.api_calls == baseline
    assert "external_ref" not in records["mail"].model_dump()
    assert env.item_id not in records["mail"].model_dump_json()


@pytest.mark.parametrize(
    "ref",
    [
        {"connection_id": "elsewhere", "item_id": "any"},
        {"connection_id": "home", "item_id": "no-such-item"},
    ],
)
async def test_listing_returns_no_field_names_when_the_source_cannot_answer(
    env: _Env, ref: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    if ref["connection_id"] != "home":
        await add_store_connection(env.provider, env.session_factory, OWNER, ref["connection_id"])
    await _link(env, external_ref=ref)

    caplog.set_level(logging.WARNING)
    caplog.clear()
    records = await env.provider.list_credentials(OWNER)

    assert [
        (record.credential_id, record.field_names)
        for record in records
        if record.source == "vaultwarden"
    ] == [("mail", [])]
    warnings = [r for r in caplog.records if "field-name lookup failed" in r.getMessage()]
    assert len(warnings) == 1
    data = warnings[0].extra_data  # type: ignore[attr-defined]
    assert data["credential_id"] == "mail"
    assert data["user_email"] == OWNER
    assert data["error_class"] in {"VaultwardenLockedError", "VaultwardenItemNotFoundError"}


async def test_listing_survives_an_unavailable_source(env: _Env) -> None:
    await _link(env)
    env.provider.external_sources["vaultwarden"] = _FailingSource(VaultwardenLockedError("x"))

    records = await env.provider.list_credentials(OWNER)

    assert [record.field_names for record in records if record.source == "vaultwarden"] == [[]]


# -- write protection -------------------------------------------------------------------


async def test_upsert_over_a_linked_row_is_refused_and_changes_nothing(env: _Env) -> None:
    await _link(env)
    before = await _row(env)

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.upsert_credential(
            credential_id="mail",
            user_email=OWNER,
            kind="token",
            label="Overwritten",
            payload={"token": "plain"},
            metadata={"idempotency_key": "k"},
        )

    assert excinfo.value.code == "credential_externally_managed"
    after = await _row(env)
    for column in (
        "label",
        "kind",
        "source",
        "external_ref",
        "version",
        "encrypted_payload",
        "metadata_json",
        "status",
    ):
        assert getattr(after, column) == getattr(before, column)


async def test_request_credential_resolution_reports_a_linked_row_as_a_rejected_resolution(
    env: _Env,
) -> None:
    await _link(env)
    notification = SimpleNamespace(
        notification_id="n1",
        payload={"credential_id": "mail", "kind": "token", "label": "Mail", "required_fields": []},
    )

    with pytest.raises(ValueError, match="external source"):
        await _approve(env, notification, "approve", response_payload={"token": "typed-by-hand"})

    assert (await _row(env)).version == 1


async def test_an_auth_challenge_answer_cannot_overwrite_a_linked_row(env: _Env) -> None:
    await _link(env, "challenge_n2")
    notification = SimpleNamespace(notification_id="n2", payload={"required_fields": []})

    with pytest.raises(ValueError, match="external source"):
        await build_auth_challenge_resolution_data(
            notification=notification,  # type: ignore[arg-type]
            decision="continue",
            user_email=OWNER,
            credentials_provider=env.provider,
            response="123456",
        )


async def test_browser_auth_state_cannot_overwrite_a_linked_row(env: _Env) -> None:
    await _link(env, "browser", kind="browser_storage_state")
    router = ToolRouter(guardrails=SimpleNamespace(), credentials_provider=env.provider)
    agent = _agent("browser")
    result = SimpleNamespace(
        metadata={
            "browser_auth_state": {
                "credential_id": "browser",
                "label": "Browser",
                "payload": {"storage_state": {"cookies": []}},
            }
        }
    )

    with pytest.raises(CredentialAccessError) as excinfo:
        await router._persist_browser_auth_state_if_needed(  # noqa: SLF001
            result,  # type: ignore[arg-type]
            SimpleNamespace(user_email=OWNER),  # type: ignore[arg-type]
            agent,
            ToolCall(call_id="browser-auth-1", name="browser_navigate", arguments={}),
        )

    assert excinfo.value.code == "credential_externally_managed"
    # The caller turns this into a recoverable tool error.
    tool_result = router._credential_error_result(excinfo.value)  # noqa: SLF001
    assert tool_result.is_error is True
    assert tool_result.metadata is not None
    assert tool_result.metadata["code"] == "credential_externally_managed"
    assert (await _row(env, "browser")).version == 1


async def test_revoke_and_delete_only_change_the_local_link(env: _Env) -> None:
    await _link(env)
    await _link(env, "second")

    assert await env.provider.revoke_credential("mail", OWNER) is True
    revoked = await env.provider.get_credential("mail", OWNER)
    assert revoked is not None and revoked.status == "revoked" and revoked.source == "vaultwarden"
    assert await env.provider.delete_credential("second", OWNER) is True
    assert await env.provider.get_credential("second", OWNER) is None
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


# -- linking ----------------------------------------------------------------------------


async def test_linking_stores_the_ref_in_columns_and_an_empty_encrypted_payload(env: _Env) -> None:
    record = await _link(env, description="Mail login", metadata={"origin": "https://mail.test"})

    row = await _row(env)
    assert record.source == "vaultwarden"
    assert record.metadata == {"origin": "https://mail.test"}
    assert record.field_names == ["fields.api key", "password", "username"]
    assert row.source == "vaultwarden"
    assert row.external_ref == {"connection_id": "home", "item_id": env.item_id}
    assert env.provider._decrypt_payload(row.encrypted_payload) == {}  # noqa: SLF001
    assert row.metadata_json == {"origin": "https://mail.test"}
    assert row.version == 1 and row.status == "active"


async def test_linking_rejects_an_existing_id_of_either_kind_without_overwriting(
    env: _Env,
) -> None:
    await env.provider.upsert_credential(
        credential_id="builtin",
        user_email=OWNER,
        kind="token",
        label="Builtin",
        payload={"token": "x"},
    )
    await _link(env)

    other_item = {"connection_id": "home", "item_id": "another-item"}
    for existing in ("builtin", "mail"):
        with pytest.raises(CredentialAccessError) as excinfo:
            await _link(env, existing, label="Replacement", external_ref=other_item)
        assert excinfo.value.code == "credential_already_exists"

    assert (await _row(env, "builtin")).source == "builtin"
    assert (await _row(env, "builtin")).label == "Builtin"
    assert (await _row(env, "mail")).label == "Mail"
    with pytest.raises(CredentialAccessError) as builtin_excinfo:
        await _link(env, "builtin", label="Replacement")
    assert builtin_excinfo.value.code == "credential_already_exists"


async def test_linking_the_same_item_again_returns_the_existing_row_unchanged(env: _Env) -> None:
    first = await _link(env)

    again = await _link(env, label="Another label")

    assert again.credential_id == first.credential_id and again.label == "Mail"
    assert again.source == "vaultwarden" and again.field_names == first.field_names
    row = await _row(env)
    assert (row.label, row.version, row.status) == ("Mail", 1, "active")


async def test_a_linked_record_names_its_connection_and_never_its_item(env: _Env) -> None:
    from cognis.api.serializers import credential_to_response

    await _link(env)
    await env.provider.upsert_credential(
        credential_id="plain", user_email=OWNER, kind="token", label="Plain", payload={"token": "t"}
    )

    responses = {
        record.credential_id: credential_to_response(record).model_dump(mode="json")
        for record in await env.provider.list_credentials(OWNER)
    }

    assert responses["mail"]["connection_id"] == "home"
    assert responses["plain"]["connection_id"] is None
    assert env.item_id not in json.dumps(responses)


async def test_a_create_only_write_never_changes_an_existing_credential(env: _Env) -> None:
    await env.provider.upsert_credential(
        credential_id="site", user_email=OWNER, kind="token", label="Site", payload={"token": "a"}
    )

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.upsert_credential(
            credential_id="site",
            user_email=OWNER,
            kind="browser_storage_state",
            label="Overwritten",
            payload={"storage_state": {"cookies": [], "origins": []}},
            create_only=True,
        )

    assert excinfo.value.code == "credential_not_allowed"
    record = await env.provider.get_credential("site", OWNER)
    assert record is not None and (record.kind, record.label, record.version) == (
        "token",
        "Site",
        1,
    )
    created = await env.provider.upsert_credential(
        credential_id="fresh",
        user_email=OWNER,
        kind="token",
        label="Fresh",
        payload={"token": "b"},
        create_only=True,
    )
    assert created.version == 1


async def test_linking_again_does_not_revive_a_revoked_or_differently_scoped_row(
    env: _Env,
) -> None:
    await _link(env)
    await env.provider.revoke_credential("mail", OWNER)
    with pytest.raises(CredentialAccessError) as revoked:
        await _link(env)
    assert revoked.value.code == "credential_already_exists"

    await _link(env, "scoped", scope="agent", agent_id="agent-1")
    with pytest.raises(CredentialAccessError) as scoped:
        await _link(env, "scoped")
    assert scoped.value.code == "credential_already_exists"


@pytest.mark.parametrize(
    "credential_id", [" mail", "mail ", "ma\nil", "ma\x00il", "ma\u200bil", "", "mail.work"]
)
async def test_linking_refuses_an_id_that_would_not_be_granted_under_the_same_name(
    env: _Env, credential_id: str
) -> None:
    with pytest.raises(CredentialAccessError) as excinfo:
        await _link(env, credential_id)

    assert excinfo.value.code == "credential_invalid_id"
    async with env.session_factory() as session:
        linked = select(CredentialRow).where(CredentialRow.source == "vaultwarden")
        assert (await session.execute(linked)).first() is None


async def test_the_same_id_can_be_linked_by_another_owner(env: _Env) -> None:
    from cognis.store.queries import create_user

    async with env.session_factory() as session:
        await create_user(
            session,
            email="bob@example.org",
            name="Bob",
            password_hash=create_password_hasher().hash("password123"),
            role="user",
        )
        await session.commit()
    await _link(env)
    await add_store_connection(env.provider, env.session_factory, "bob@example.org", "bobs")
    other = await _link_with(
        env.provider,
        env,
        user_email="bob@example.org",
        external_ref={"connection_id": "bobs", "item_id": env.item_id},
    )

    assert other.user_email == "bob@example.org"


# -- owner binding ----------------------------------------------------------------------


async def _create_bob(env: _Env) -> str:
    from cognis.store.queries import create_user

    async with env.session_factory() as session:
        await create_user(
            session,
            email="bob@example.org",
            name="Bob",
            password_hash=create_password_hasher().hash("password123"),
            role="user",
        )
        await session.commit()
    return "bob@example.org"


async def test_another_user_cannot_link_to_the_connection(env: _Env) -> None:
    bob = await _create_bob(env)

    with pytest.raises(CredentialAccessError) as excinfo:
        await _link(env, user_email=bob)

    assert excinfo.value.code == "credential_source_not_allowed"
    assert OWNER not in str(excinfo.value)
    assert [e for e in _chain(excinfo.value) if not isinstance(e, CredentialAccessError)] == []
    assert await env.provider.get_credential("mail", bob) is None


async def test_a_row_of_another_user_neither_resolves_nor_lists_names(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    bob = await _create_bob(env)
    # A row that reached the table without the link path (for example an older owner).
    await _link(env)
    async with env.session_factory() as session:
        await session.execute(
            update(CredentialRow)
            .where(CredentialRow.credential_id == "mail")
            .values(user_email=bob)
        )
        await session.commit()

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=bob
        )
    caplog.set_level(logging.WARNING)
    records = await env.provider.list_credentials(bob)

    assert excinfo.value.code == "credential_source_unavailable"
    assert OWNER not in str(excinfo.value)
    assert [(record.credential_id, record.field_names) for record in records] == [("mail", [])]
    assert SECRET not in caplog.text


async def test_the_owner_keeps_resolving_next_to_another_user(env: _Env) -> None:
    await _create_bob(env)
    await _link(env)

    resolved = await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )

    assert resolved.value == SECRET


@pytest.mark.parametrize(
    "external_ref",
    [
        {"connection_id": "home"},
        {"item_id": "x"},
        {"connection_id": "home", "item_id": "x", "extra": "y"},
        {"connection_id": "", "item_id": "x"},
        {"connection_id": "home", "item_id": 7},
        {"connection_id": "ho me", "item_id": "x"},
        {"connection_id": "home", "item_id": "x" * 300},
        ["home", "x"],
        None,
    ],
)
async def test_linking_validates_the_external_ref_strictly(env: _Env, external_ref: Any) -> None:
    with pytest.raises(ValueError, match="external_ref"):
        await _link(env, external_ref=external_ref)

    assert await env.provider.get_credential("mail", OWNER) is None


async def test_linking_rejects_unregistered_sources_ephemeral_metadata_and_bad_scope(
    env: _Env,
) -> None:
    with pytest.raises(ValueError, match="Unknown credential source"):
        await _link(env, source="keepass")
    del env.provider.external_sources["vaultwarden"]
    with pytest.raises(CredentialAccessError) as excinfo:
        await _link(env)
    assert excinfo.value.code == "credential_source_unavailable"
    env.provider.external_sources["vaultwarden"] = env.source
    with pytest.raises(CredentialAccessError) as invalid:
        await _link(env, metadata={"ephemeral": False})
    assert invalid.value.code == "credential_invalid_metadata"
    with pytest.raises(ValueError, match="agent_id"):
        await _link(env, scope="agent")
    with pytest.raises(ValueError, match="kind"):
        await _link(env, kind="nonsense")

    assert await env.provider.get_credential("mail", OWNER) is None


async def test_linking_does_not_touch_the_network(env: _Env) -> None:
    env.server.online = False
    baseline = env.server.api_calls

    await _link(env, external_ref={"connection_id": "home", "item_id": "unchecked-item"})

    assert env.server.api_calls == baseline
    assert [call for call in env.source.calls if call[0] == "resolve"] == []


# -- listing for an agent -----------------------------------------------------------------


async def test_agent_listing_filters_by_grant_and_scope_before_asking_the_source(
    env: _Env,
) -> None:
    await _link(env, "granted")
    await _link(env, "ungranted")
    await _link(env, "mine", scope="agent", agent_id="agent-1")
    await _link(env, "theirs", scope="agent", agent_id="agent-2")
    await env.provider.upsert_credential(
        credential_id="plain",
        user_email=OWNER,
        kind="token",
        label="Plain",
        payload={"token": "x"},
    )
    env.source.calls.clear()

    records = await env.provider.list_credentials_for_agent(
        OWNER, _agent("granted", "mine", "theirs", "plain")
    )

    assert sorted(record.credential_id for record in records) == ["granted", "mine", "plain"]
    by_id = {record.credential_id: record for record in records}
    assert by_id["granted"].field_names == ["fields.api key", "password", "username"]
    assert by_id["plain"].field_names == ["token"]
    # One source lookup per visible linked row: none for the ungranted or foreign-scoped rows.
    assert env.source.calls == [("field_names", ""), ("field_names", "")]


async def test_agent_listing_without_any_grant_never_calls_the_source(env: _Env) -> None:
    await _link(env)
    env.source.calls.clear()

    assert await env.provider.list_credentials_for_agent(OWNER, _agent()) == []
    assert env.source.calls == []


async def test_credential_exists_does_not_call_the_source(env: _Env) -> None:
    await _link(env)
    env.source.calls.clear()

    assert await env.provider.credential_exists("mail", OWNER) is True
    assert await env.provider.credential_exists("mail", "bob@example.org") is False
    assert await env.provider.credential_exists("nope", OWNER) is False
    assert env.source.calls == []


# -- locator stays out of metadata and logs -------------------------------------------------


@pytest.mark.parametrize(
    "metadata",
    [
        {"item_id": "x"},
        {"connection_id": "home"},
        {"domain": "mail.test", "notes": "x"},
        {"domain": 7},
        {"origin": None},
        {"ephemeral": True},
    ],
)
async def test_linking_accepts_only_domain_and_origin_strings_as_metadata(
    env: _Env, metadata: dict[str, Any]
) -> None:
    with pytest.raises(CredentialAccessError) as excinfo:
        await _link(env, metadata=metadata)

    assert excinfo.value.code == "credential_invalid_metadata"
    assert await env.provider.get_credential("mail", OWNER) is None


def _quiet_sqlite_driver_trace(caplog: pytest.LogCaptureFixture) -> None:
    """Keep aiosqlite's DEBUG trace out: it prints every bound SQL parameter.

    The stored row must hold its locators, so that trace always contains them; it is the
    test database driver's, not a log line of the linked paths. Without this, whether the
    trace was captured depended on test order (a stale logger level cache).
    """
    caplog.set_level(logging.INFO, logger="aiosqlite")


async def test_no_log_line_of_the_linked_paths_contains_the_item_id(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _quiet_sqlite_driver_trace(caplog)
    await _link(env)
    await _link(env, "gone", external_ref={"connection_id": "home", "item_id": "item-gone-91"})
    await env.provider.list_credentials(OWNER)
    await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    with pytest.raises(CredentialAccessError):
        await env.provider.resolve_ref(
            "$credential:gone.password", agent=_agent("gone"), user_email=OWNER
        )

    everything = " ".join(record.getMessage() + repr(vars(record)) for record in caplog.records)
    assert env.item_id not in everything
    assert "item-gone-91" not in everything


# -- expiry and time zones ------------------------------------------------------------------


async def test_an_aware_expiry_is_stored_as_utc(env: _Env) -> None:
    noon_plus_two = datetime(2030, 6, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))

    await env.provider.upsert_credential(
        credential_id="offset",
        user_email=OWNER,
        kind="token",
        label="Offset",
        payload={"token": "x"},
        expires_at=noon_plus_two,
        last_verified_at=noon_plus_two,
    )

    row = await _row(env, "offset")
    assert row.expires_at is not None and row.last_verified_at is not None
    assert row.expires_at.replace(tzinfo=None) == datetime(2030, 6, 1, 10, 0)
    assert row.last_verified_at.replace(tzinfo=None) == datetime(2030, 6, 1, 10, 0)


async def test_an_expiry_in_the_past_given_with_an_offset_is_expired(env: _Env) -> None:
    # The instant is 30 minutes ago; its wall clock in +02:00 reads 90 minutes in the future.
    instant = datetime.now(UTC) - timedelta(minutes=30)
    await env.provider.upsert_credential(
        credential_id="offset",
        user_email=OWNER,
        kind="token",
        label="Offset",
        payload={"token": "x"},
        expires_at=instant.astimezone(timezone(timedelta(hours=2))),
    )

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.resolve_ref(
            "$credential:offset.token", agent=_agent("offset"), user_email=OWNER
        )

    assert excinfo.value.code == "credential_expired"


# -- concurrent writers ---------------------------------------------------------------------


def _competitor(env: _Env) -> EncryptedDBCredentialsProvider:
    return EncryptedDBCredentialsProvider(
        env.session_factory, env.key_path, external_sources={"vaultwarden": env.source.inner}
    )


async def test_upsert_that_loses_the_race_to_a_link_reports_externally_managed(env: _Env) -> None:
    async def competing_link() -> None:
        await _link_with(_competitor(env), env)

    env.tracked.before_commit = competing_link

    with pytest.raises(CredentialAccessError) as excinfo:
        await env.provider.upsert_credential(
            credential_id="mail",
            user_email=OWNER,
            kind="token",
            label="Typed by hand",
            payload={"token": "plain"},
        )

    assert excinfo.value.code == "credential_externally_managed"
    row = await _row(env)
    assert row.source == "vaultwarden" and row.label == "Mail" and row.version == 1


async def test_upsert_that_loses_the_race_to_a_builtin_row_updates_it_once(env: _Env) -> None:
    async def competing_upsert() -> None:
        await _competitor(env).upsert_credential(
            credential_id="mail",
            user_email=OWNER,
            kind="token",
            label="First",
            payload={"token": "first"},
        )

    env.tracked.before_commit = competing_upsert

    record = await env.provider.upsert_credential(
        credential_id="mail",
        user_email=OWNER,
        kind="token",
        label="Second",
        payload={"token": "second"},
    )

    row = await _row(env)
    assert (record.label, record.version) == ("Second", 2)
    assert (row.label, row.version, row.source) == ("Second", 2, "builtin")
    assert env.provider._decrypt_payload(row.encrypted_payload) == {"token": "second"}  # noqa: SLF001


RACE_BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


async def _race_a_link(
    env: _Env, backend: str, competing: Callable[[], Awaitable[Any]]
) -> tuple[bool, Any]:
    """Run ``_link`` with ``competing`` written between its read and its insert.

    The link first writes its connection row (see ``credential_store_locks``). On PostgreSQL
    that is a row lock, which does not block an insert into ``credentials``: the competitor
    commits first and the link takes its insert-race path. On SQLite it is the database write
    lock, so the competitor cannot write until the link commits: it is blocked and the link
    wins by construction. Returns whether the competitor was blocked, and the link's outcome
    (the record, or the error it raised).
    """

    blocked = False

    async def hook() -> None:
        nonlocal blocked
        try:
            await competing()
        except OperationalError as exc:
            assert backend == "sqlite" and "database is locked" in str(exc)
            blocked = True

    env.tracked.before_commit = hook
    try:
        outcome: Any = await _link(env)
    except CredentialAccessError as exc:
        outcome = exc
    return blocked, outcome


async def _race_a_link_against_a_link(
    env: _Env, backend: str, competing: Callable[[], Awaitable[Any]]
) -> tuple[Any, Any]:
    """Run ``_link`` while ``competing`` links on the same connection from another session.

    Both links first write the same connection row, so they serialize on both databases: the
    competitor waits (PostgreSQL row lock) or is refused (SQLite write lock) until the first
    link commits, then meets the committed row. Returns the first link's record and the
    competitor's outcome after that commit (its record, or the error it raised).
    """

    started: asyncio.Task[Any] | None = None

    async def hook() -> None:
        nonlocal started
        if backend == "postgres":
            started = asyncio.create_task(competing())
            await asyncio.sleep(0.5)
            assert not started.done(), "the competing link must wait for the connection lock"
            return
        with pytest.raises(OperationalError, match="database is locked"):
            await competing()

    env.tracked.before_commit = hook
    record = await _link(env)
    try:
        late = await asyncio.wait_for(started, 30) if started else await competing()
    except CredentialAccessError as exc:
        late = exc
    return record, late


@RACE_BACKENDS
async def test_link_that_loses_the_race_to_a_builtin_upsert_reports_already_exists(
    env: _Env, backend: str
) -> None:
    async def competing_upsert() -> None:
        await _competitor(env).upsert_credential(
            credential_id="mail",
            user_email=OWNER,
            kind="token",
            label="Builtin",
            payload={"token": "x"},
        )

    blocked, outcome = await _race_a_link(env, backend, competing_upsert)

    if backend == "postgres":
        assert not blocked
        assert isinstance(outcome, CredentialAccessError)
        assert outcome.code == "credential_already_exists"
        row = await _row(env)
        assert row.source == "builtin" and row.label == "Builtin"
        return
    # The link holds the write lock, so it wins; the upsert that was blocked then meets a link.
    assert blocked and outcome.source == "vaultwarden"
    with pytest.raises(CredentialAccessError) as excinfo:
        await competing_upsert()
    assert excinfo.value.code == "credential_externally_managed"
    assert (await _row(env)).source == "vaultwarden"


@RACE_BACKENDS
async def test_concurrent_identical_links_serialize_and_the_second_returns_the_first_row(
    env: _Env, backend: str
) -> None:
    async def competing_link() -> Any:
        return await _link_with(_competitor(env), env, label="Other")

    record, late = await _race_a_link_against_a_link(env, backend, competing_link)

    assert record.label == "Mail"
    # The same link after the first commits is an idempotent success with the committed row.
    assert late.label == "Mail" and late.source == "vaultwarden"
    assert (await _row(env)).label == "Mail"


@RACE_BACKENDS
async def test_concurrent_link_of_another_item_serializes_and_reports_already_exists(
    env: _Env, backend: str
) -> None:
    async def competing_link() -> Any:
        return await _link_with(
            _competitor(env),
            env,
            label="Other",
            external_ref={"connection_id": "home", "item_id": "another-item"},
        )

    record, late = await _race_a_link_against_a_link(env, backend, competing_link)

    assert record.label == "Mail"
    assert isinstance(late, CredentialAccessError)
    assert late.code == "credential_already_exists"
    assert (await _row(env)).label == "Mail"


async def test_an_unrelated_integrity_error_in_upsert_propagates(env: _Env) -> None:
    async def failing_commit() -> None:
        raise IntegrityError(
            "INSERT", {}, Exception("NOT NULL constraint failed: credentials.label")
        )

    env.tracked.before_commit = failing_commit
    with pytest.raises(IntegrityError):
        await env.provider.upsert_credential(
            credential_id="plain",
            user_email=OWNER,
            kind="token",
            label="Plain",
            payload={"token": "x"},
        )


async def _link_with(provider: EncryptedDBCredentialsProvider, env: _Env, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "credential_id": "mail",
        "user_email": OWNER,
        "source": "vaultwarden",
        "external_ref": {"connection_id": "home", "item_id": env.item_id},
        "kind": "username_password",
        "label": "Mail",
    }
    return await provider.link_external_credential(**{**arguments, **overrides})


async def test_an_unexpected_integrity_error_becomes_a_chainless_link_failure(
    env: _Env, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    _quiet_sqlite_driver_trace(caplog)
    await add_store_connection(env.provider, env.session_factory, OWNER, "conn-locator-77")
    first = await _link(env, "first")
    first_row = await _row(env, first.credential_id)

    # A real primary-key violation that is not the credential-ID conflict: the new row
    # reuses the first one's row ID.
    from cognis.providers.credentials import encrypted_db

    monkeypatch.setattr(
        encrypted_db.uuid,
        "uuid4",
        lambda: SimpleNamespace(hex=first_row.row_id.removeprefix("credrow_") + "0" * 20),
    )
    with pytest.raises(CredentialAccessError) as excinfo:
        await _link(
            env,
            "orphan",
            external_ref={"connection_id": "conn-locator-77", "item_id": "item-locator-88"},
        )

    assert excinfo.value.code == "credential_link_failed"
    assert excinfo.value.message == "Linking the credential failed"
    assert not any(isinstance(item, IntegrityError) for item in _chain(excinfo.value))
    assert excinfo.value.__cause__ is None and excinfo.value.__context__ is None
    logged = " ".join(record.getMessage() + repr(vars(record)) for record in caplog.records)
    assert "credential: linking failed" in logged
    assert "IntegrityError" in logged
    for locator in ("conn-locator-77", "item-locator-88", env.item_id):
        assert locator not in logged
        assert locator not in str(excinfo.value)
    assert await env.provider.get_credential("orphan", OWNER) is None


# -- connection state, health and event reporting --------------------------------------------


async def test_the_first_resolve_unlocks_a_connection_that_has_no_client_yet(env: _Env) -> None:
    await _link(env)
    await env.connections.aclose()
    fresh = VaultwardenConnections(
        session_factory=env.session_factory,
        read_account=env.provider.read_owner_credential,
        replica_id="unit-replica",
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(env.server.handler)
        ),
    )
    provider = EncryptedDBCredentialsProvider(
        env.session_factory,
        env.key_path,
        external_sources={"vaultwarden": VaultwardenCredentialSource(fresh)},
    )
    try:
        assert fresh.replica_state("home", revision=1, credential_version=1) == "idle"
        resolved = await provider.resolve_ref(
            "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
        )
        assert resolved.value == SECRET
        assert fresh.replica_state("home", revision=1, credential_version=1) == "ready"
    finally:
        await fresh.aclose()


async def test_health_counts_connection_states_without_naming_any(env: _Env) -> None:
    healthy = await env.provider.health()

    assert healthy.status == "healthy"
    assert healthy.details is not None
    # Health is public and spans every user: counts only, no connection ID or error code.
    assert healthy.details["vaultwarden"] == {"ready": 1}
    rendered = healthy.model_dump_json()
    assert SECRET not in rendered and env.item_id not in rendered and OWNER not in rendered
    assert "vault.example.org" not in rendered and "home" not in rendered


async def test_an_unreachable_vault_before_the_first_unlock_degrades_health_never_down(
    env: _Env,
) -> None:
    await env.connections.aclose()
    fresh = VaultwardenConnections(
        session_factory=env.session_factory,
        read_account=env.provider.read_owner_credential,
        replica_id="unit-replica",
        sleep=lambda _: asyncio.sleep(3600),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(env.server.handler)
        ),
    )
    provider = EncryptedDBCredentialsProvider(
        env.session_factory,
        env.key_path,
        external_sources={"vaultwarden": VaultwardenCredentialSource(fresh)},
    )
    env.server.online = False
    try:
        with pytest.raises(VaultwardenUnavailableError):
            await fresh.acquire("home", user_email=OWNER)
        health = await provider.health()
    finally:
        await fresh.aclose()

    assert health.status == "degraded"
    assert health.details is not None
    assert health.details["vaultwarden"] == {"error": 1}


async def test_a_stale_snapshot_degrades_health(env: _Env) -> None:
    await _link(env)
    env.server.online = False
    await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )

    health = await env.provider.health()

    assert health.status == "degraded"
    assert health.details is not None and health.details["vaultwarden"] == {"stale": 1}


async def _drain_events(env: _Env, count: int) -> list[dict[str, Any]]:
    for _ in range(200):
        if len(env.server.events) >= count:
            break
        await asyncio.sleep(0.01)
    return env.server.events


async def test_a_linked_resolve_reports_one_viewed_event_and_a_failed_read_none(
    env: _Env,
) -> None:
    await _link(env)

    await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    with pytest.raises(CredentialAccessError):
        await env.provider.resolve_ref(
            "$credential:mail.missing", agent=_agent("mail"), user_email=OWNER
        )
    events = await _drain_events(env, 1)
    await asyncio.sleep(0.05)

    assert [(event["type"], event["cipherId"]) for event in env.server.events] == [
        (1107, env.item_id)
    ]
    assert len(events) == 1  # the failed read reported nothing


async def test_a_failing_event_report_does_not_affect_the_resolve_or_leak_the_item(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    await _link(env)
    env.server.events_status = 503
    caplog.set_level(logging.DEBUG)

    resolved = await env.provider.resolve_ref(
        "$credential:mail.password", agent=_agent("mail"), user_email=OWNER
    )
    for _ in range(200):
        if any("reporting accesses failed" in r.getMessage() for r in caplog.records):
            break
        await asyncio.sleep(0.01)

    assert resolved.value == SECRET
    assert any("reporting accesses failed" in r.getMessage() for r in caplog.records)
    assert env.item_id not in caplog.text


# -- browsing and linking through the agent tools ---------------------------------------


async def _vault_listing(
    env: _Env, user_email: str = OWNER, agent_id: str = "agent-1", **arguments: Any
) -> dict[str, Any]:
    from cognis.core.credential_link import list_store_items

    result, is_error = await list_store_items(
        env.provider,
        user_email=user_email,
        agent_id=agent_id,
        arguments={"store": "home", **arguments},
    )
    result["_is_error"] = is_error
    return result


async def test_list_store_items_returns_metadata_only_for_the_owner(env: _Env) -> None:
    env.server.add(
        env.server.item_key_cipher(
            name="Notes",
            cipher_type=2,
            notes="note-body-secret-31",
        )
    )
    env.server.add(
        env.server.item_key_cipher(
            name="Deploy key",
            cipher_type=5,
            ssh_key={"private": "PRIVATE-BODY-77", "public": "ssh-ed25519 AAAA"},
        )
    )
    env.clock[0] += 31  # the sync happens on the next freshness check

    result = await _vault_listing(env)

    assert result["_is_error"] is False
    # An agent reads here whether the vault takes changes.
    assert result["store"] == {"connection_id": "home", "name": "home", "read_only": True}
    assert result["collections"] == [{"id": COLLECTION_ID, "name": COLLECTION_NAME}]
    by_name = {entry["name"]: entry for entry in result["items"]}
    assert set(by_name) == {"Mail", "Notes", "Deploy key"}
    mail = by_name["Mail"]
    assert mail["connection_id"] == "home"
    assert mail["item_id"] == env.item_id
    assert mail["type"] == "login"
    assert mail["field_names"] == ["fields.api key", "password", "username"]
    assert mail["uri_origins"] == []
    assert mail["collections"] == [{"id": COLLECTION_ID, "name": COLLECTION_NAME}]
    assert by_name["Notes"]["type"] == "secure_note"
    assert by_name["Deploy key"]["type"] == "ssh_key"
    assert all("linked_credential_id" not in entry for entry in result["items"])
    rendered = json.dumps(result)
    for secret in (SECRET, "custom-field-value", "note-body-secret-31", "PRIVATE-BODY-77"):
        assert secret not in rendered
    assert set(mail) == {
        "connection_id",
        "item_id",
        "name",
        "type",
        "field_names",
        "uri_origins",
        "collections",
    }


async def test_list_store_items_filters_by_name_ignoring_case(env: _Env) -> None:
    env.server.add(env.server.item_key_cipher(name="Bank login", login={"password": "x"}))
    env.clock[0] += 31

    assert [e["name"] for e in (await _vault_listing(env, query="BANK"))["items"]] == ["Bank login"]
    assert (await _vault_listing(env, query="nothing-matches"))["items"] == []
    assert len((await _vault_listing(env))["items"]) == 2


async def test_list_store_items_filters_by_collection_id_or_name(env: _Env) -> None:
    env.server.add(env.server.item_key_cipher(name="Elsewhere", login={"password": "x"}))
    env.server.ciphers[-1]["collectionIds"] = []
    env.clock[0] += 31

    for wanted in (COLLECTION_ID, COLLECTION_NAME, COLLECTION_NAME.upper()):
        names = [e["name"] for e in (await _vault_listing(env, collection=wanted))["items"]]
        assert names == ["Mail"], wanted
    empty = await _vault_listing(env, collection="No such collection")
    assert empty["items"] == []
    # The collections stay listed, so the agent can pick a real one.
    assert empty["collections"] == [{"id": COLLECTION_ID, "name": COLLECTION_NAME}]


async def test_list_store_items_shows_operator_mode_only_to_an_operator(env: _Env) -> None:
    from cognis.store.models import CredentialStoreOperatorRow

    assert "operator_mode" not in (await _vault_listing(env))["items"][0]
    async with env.session_factory() as session:
        session.add(
            CredentialStoreOperatorRow(
                connection_id="home", agent_id="agent-1", mode="read", created_by=OWNER
            )
        )
        await session.commit()

    assert (await _vault_listing(env))["items"][0]["operator_mode"] == "read"
    # Another agent of the user is not an operator.
    assert "operator_mode" not in (await _vault_listing(env, agent_id="agent-2"))["items"][0]


async def test_list_store_items_marks_an_item_that_is_already_linked(env: _Env) -> None:
    await _link(env, "mail-link")

    result = await _vault_listing(env)

    assert [e.get("linked_credential_id") for e in result["items"]] == ["mail-link"]


async def test_list_store_items_gives_an_id_only_for_a_link_a_request_can_reuse(
    env: _Env,
) -> None:
    revoked_id = env.server.add(env.server.item_key_cipher(name="Revoked", login={"password": "x"}))
    scoped_id = env.server.add(env.server.item_key_cipher(name="Scoped", login={"password": "x"}))
    free_id = env.server.add(env.server.item_key_cipher(name="Free", login={"password": "x"}))
    env.clock[0] += 31
    await _link(env, "mail-link")
    await _link(env, "revoked-link", external_ref={"connection_id": "home", "item_id": revoked_id})
    await env.provider.revoke_credential("revoked-link", OWNER)
    await _link(
        env,
        "scoped-link",
        external_ref={"connection_id": "home", "item_id": scoped_id},
        scope="agent",
        agent_id="agent-1",
    )

    by_name = {entry["name"]: entry for entry in (await _vault_listing(env))["items"]}

    assert by_name["Mail"]["linked_credential_id"] == "mail-link"
    assert "linked_credential_state" not in by_name["Mail"]
    for name in ("Revoked", "Scoped"):
        assert by_name[name]["linked_credential_state"] == "unavailable"
        assert "linked_credential_id" not in by_name[name]
    assert "linked_credential_id" not in by_name["Free"]
    assert "linked_credential_state" not in by_name["Free"]
    assert free_id == by_name["Free"]["item_id"]


async def test_a_reusable_link_wins_over_an_unavailable_one_for_the_same_item(env: _Env) -> None:
    await _link(env, "a-old")
    await env.provider.revoke_credential("a-old", OWNER)
    await _link(env, "b-new")

    [entry] = (await _vault_listing(env))["items"]

    assert entry["linked_credential_id"] == "b-new"
    assert "linked_credential_state" not in entry


async def _add_user_with_connection(
    env: _Env, email: str, connection_id: str, **kwargs: Any
) -> None:
    from cognis.store.queries import create_user
    from tests.unit.store_connections import add_store_connection

    async with env.session_factory() as session:
        await create_user(session, email=email, name=email, password_hash="h", role="user")
        await session.commit()
    await add_store_connection(env.provider, env.session_factory, email, connection_id, **kwargs)


async def test_a_store_resolves_by_id_by_name_and_as_vault(env: _Env) -> None:
    from cognis.store.models import CredentialStoreConnectionRow

    async with env.session_factory() as session:
        row = await session.get(CredentialStoreConnectionRow, "home")
        assert row is not None
        row.name = "Family vault"
        row.read_only = False
        await session.commit()

    for store in ("home", "Family vault", "vault"):
        result = await _vault_listing(env, store=store)
        assert result["_is_error"] is False, store
        assert result["store"] == {
            "connection_id": "home",
            "name": "Family vault",
            "read_only": False,
        }


async def test_an_unknown_foreign_or_disabled_store_is_the_same_store_not_found(env: _Env) -> None:
    from tests.unit.store_connections import add_store_connection

    await _add_user_with_connection(env, "bob@example.org", "bobs")
    await add_store_connection(env.provider, env.session_factory, OWNER, "off", enabled=False)

    answers = []
    for store in ("missing", "bobs", "off"):
        result = await _vault_listing(env, store=store)
        assert result["_is_error"] is True
        assert result["items"] == [] and result["error"] == "store_not_found", store
        answers.append(json.dumps(result))
    assert len(set(answers)) == 1  # the answer does not tell which case it was


async def test_vault_needs_exactly_one_enabled_connection(env: _Env) -> None:
    from tests.unit.store_connections import add_store_connection

    await add_store_connection(env.provider, env.session_factory, OWNER, "work")

    result = await _vault_listing(env, store="vault")

    assert result["_is_error"] is True and result["error"] == "store_ambiguous"
    assert "home (home)" in result["message"] and "work (work)" in result["message"]
    assert (await _vault_listing(env, store="home"))["_is_error"] is False

    nobody = await _vault_listing(env, user_email="bob@example.org", store="vault")
    assert nobody["error"] == "store_not_found"


async def test_vault_with_an_enabled_and_a_disabled_connection_is_ambiguous(env: _Env) -> None:
    from tests.unit.store_connections import add_store_connection

    await add_store_connection(env.provider, env.session_factory, OWNER, "off", enabled=False)

    result = await _vault_listing(env, store="vault")

    assert result["_is_error"] is True and result["error"] == "store_ambiguous"
    assert "home (home)" in result["message"] and "off" not in result["message"]


async def test_vault_is_a_reserved_alias_even_when_a_connection_is_named_vault(
    env: _Env,
) -> None:
    from cognis.store.models import CredentialStoreConnectionRow
    from tests.unit.store_connections import add_store_connection

    async with env.session_factory() as session:
        row = await session.get(CredentialStoreConnectionRow, "home")
        assert row is not None
        row.name = "vault"
        await session.commit()
    await add_store_connection(env.provider, env.session_factory, OWNER, "off", enabled=False)

    result = await _vault_listing(env, store="vault")

    assert result["_is_error"] is True and result["error"] == "store_ambiguous"
    assert (await _vault_listing(env, store="home"))["_is_error"] is False


async def test_vault_with_only_a_disabled_connection_is_store_not_found(env: _Env) -> None:
    from cognis.store.models import CredentialStoreConnectionRow

    async with env.session_factory() as session:
        row = await session.get(CredentialStoreConnectionRow, "home")
        assert row is not None
        row.enabled = False
        await session.commit()

    result = await _vault_listing(env, store="vault")

    assert result["_is_error"] is True and result["error"] == "store_not_found"


async def test_a_connection_disabled_after_the_store_was_resolved_is_store_not_found(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.store.models import CredentialStoreConnectionRow

    resolve = env.provider.resolve_store

    async def resolve_then_disable(*args: Any, **kwargs: Any) -> Any:
        found = await resolve(*args, **kwargs)
        async with env.session_factory() as session:
            row = await session.get(CredentialStoreConnectionRow, "home")
            assert row is not None
            row.enabled = False
            await session.commit()
        return found

    monkeypatch.setattr(env.provider, "resolve_store", resolve_then_disable)

    result = await _vault_listing(env)

    assert result["_is_error"] is True and result["error"] == "store_not_found"
    assert result["items"] == []


async def test_items_and_collections_come_from_one_source_call(env: _Env) -> None:
    await _vault_listing(env)

    assert [call for call in env.source.calls if call[0] == "browse"] == [("browse", "home")]


async def test_list_store_items_reports_an_unavailable_source_as_an_error_state(
    env: _Env,
) -> None:
    env.provider.external_sources["vaultwarden"] = _FailingSource(VaultwardenLockedError("x"))

    result = await _vault_listing(env)

    assert result["_is_error"] is True
    assert result["items"] == [] and result["error"] == "source_unavailable"


async def test_list_store_items_reports_a_snapshot_that_cannot_be_verified_as_stale(
    env: _Env,
) -> None:
    env.server.online = False

    result = await _vault_listing(env)

    assert result["_is_error"] is True
    assert result["items"] == [] and result["error"] == "source_stale"


async def test_list_store_items_stops_at_the_limit_and_says_so(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cognis.core.credential_link as credential_link

    env.server.add(env.server.item_key_cipher(name="Second", login={"password": "x"}))
    env.clock[0] += 31
    monkeypatch.setattr(credential_link, "MAX_LISTED_ITEMS", 1)

    result = await _vault_listing(env)

    assert len(result["items"]) == 1
    assert (result["truncated"], result["total"]) == (True, 2)


def _link_arguments(env: _Env, **overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "credential_id": "mail",
        "link": {"connection_id": "home", "item_id": env.item_id},
    }
    return {**arguments, **overrides}


async def test_a_link_request_derives_kind_and_shows_only_metadata(env: _Env) -> None:
    from cognis.core.credential_link import plan_credential_link

    plan = await plan_credential_link(
        env.provider, user_email=OWNER, arguments=_link_arguments(env)
    )

    assert plan.kind == "username_password"
    assert plan.payload() == {
        "connection_id": "home",
        "item_id": env.item_id,
        "item_name": "Mail",
        "item_type": "login",
        "field_names": ["fields.api key", "password", "username"],
    }
    assert SECRET not in json.dumps(plan.payload())


@pytest.mark.parametrize(
    ("cipher_type", "kwargs"),
    [(2, {"notes": "n"}), (5, {"ssh_key": {"private": "p", "public": "q"}})],
)
async def test_notes_and_ssh_keys_are_linked_as_text(
    env: _Env, cipher_type: int, kwargs: dict[str, Any]
) -> None:
    from cognis.core.credential_link import plan_credential_link

    item_id = env.server.add(
        env.server.item_key_cipher(name="Other", cipher_type=cipher_type, **kwargs)
    )
    env.clock[0] += 31

    plan = await plan_credential_link(
        env.provider,
        user_email=OWNER,
        arguments={"credential_id": "other", "link": {"connection_id": "home", "item_id": item_id}},
    )

    assert plan.kind == "text"


async def test_a_link_request_for_a_foreign_owner_a_missing_item_or_a_conflicting_kind_is_refused(
    env: _Env,
) -> None:
    from cognis.core.credential_link import CredentialLinkError, plan_credential_link

    cases = [
        ({"user_email": "bob@example.org"}, _link_arguments(env), "credential_source_not_allowed"),
        (
            {},
            _link_arguments(env, link={"connection_id": "home", "item_id": "no-such-item"}),
            "credential_source_item_missing",
        ),
        (
            {},
            _link_arguments(env, link={"connection_id": "elsewhere", "item_id": env.item_id}),
            # An unknown connection reads like a foreign one, so its existence is not revealed.
            "credential_source_not_allowed",
        ),
        ({}, _link_arguments(env, kind="token"), "credential_link_kind_conflict"),
    ]
    for extra, arguments, code in cases:
        with pytest.raises(CredentialLinkError) as excinfo:
            await plan_credential_link(
                env.provider, **{"user_email": OWNER, **extra}, arguments=arguments
            )
        assert excinfo.value.code == code
        assert env.item_id not in excinfo.value.message and OWNER not in excinfo.value.message
    # An explicit kind that matches the item type is fine.
    plan = await plan_credential_link(
        env.provider, user_email=OWNER, arguments=_link_arguments(env, kind="username_password")
    )
    assert plan.kind == "username_password"


def test_request_argument_rules_cover_required_fields_link_scope_and_the_id() -> None:
    from cognis.core.credential_link import request_argument_errors

    link = {"connection_id": "home", "item_id": "item"}
    assert len(request_argument_errors({"credential_id": "x"})) == 2
    assert len(request_argument_errors({"credential_id": "x", "kind": "token"})) == 1
    assert request_argument_errors({"credential_id": "x", "kind": "token", "label": "L"}) == []
    assert request_argument_errors({"credential_id": "x", "link": link}) == []
    # A link never names its own scope or recipient.
    assert len(request_argument_errors({"credential_id": "x", "link": link, "scope": "user"})) == 1
    assert len(request_argument_errors({"credential_id": "x", "link": link, "agent_id": "a"})) == 1
    for bad_id in (" x", "x ", "x\ny", "x\x00", ""):
        assert request_argument_errors({"credential_id": bad_id, "link": link}), bad_id
    # Without a link the ID rules are the existing ones.
    assert request_argument_errors({"credential_id": " x", "kind": "token", "label": "L"}) == []


def test_link_metadata_reads_the_first_origin_in_either_form() -> None:
    from cognis.providers.credentials.external import ExternalItem

    def item(*origins: str) -> ExternalItem:
        return ExternalItem("home", "i", "Item", "login", (), origins)

    assert link_metadata(item()) == {}
    assert link_metadata(item("https://shop.example.org:8443", "https://other.example.org")) == {
        "origin": "https://shop.example.org:8443",
        "domain": "shop.example.org",
    }
    # A stored bare host has no scheme: only the domain is known.
    assert link_metadata(item("shop.example.org", "https://other.example.org")) == {
        "domain": "shop.example.org"
    }
    assert link_metadata(item("shop.example.org:8443")) == {"domain": "shop.example.org"}
    assert link_metadata(item("[2001:db8::1]:8443")) == {"domain": "2001:db8::1"}


async def test_approving_a_link_of_an_item_with_a_bare_host_keeps_only_its_domain(
    env: _Env,
) -> None:
    item_id = env.server.add(
        env.server.item_key_cipher(
            name="Bare", login={"username": "a", "password": "b", "uri": "bare.example.org/login"}
        )
    )
    env.clock[0] += 31
    notification = SimpleNamespace(
        notification_id="n-bare",
        payload={
            "credential_id": "bare",
            "kind": "username_password",
            "label": "Bare",
            "required_fields": [],
            "link": {
                "connection_id": "home",
                "item_id": item_id,
                "item_name": "Bare",
                "item_type": "login",
                "field_names": [],
            },
        },
    )

    await _approve(env, notification, "approve")

    assert (await _row(env, "bare")).metadata_json == {"domain": "bare.example.org"}


async def _link_notification(env: _Env, **overrides: Any) -> SimpleNamespace:
    from cognis.core.credential_link import plan_credential_link

    plan = await plan_credential_link(
        env.provider, user_email=OWNER, arguments=_link_arguments(env)
    )
    payload = {
        "credential_id": "mail",
        "kind": plan.kind,
        "label": plan.item_name,
        "scope": "user",
        "agent_id": None,
        "metadata": {},
        "required_fields": [],
        "link": plan.payload(),
        **overrides,
    }
    return SimpleNamespace(notification_id="n-link", payload=payload)


async def test_approving_a_link_creates_a_linked_row_the_agent_can_resolve(env: _Env) -> None:
    from cognis.core.credential_grants import grant_credential_to_agent_definition

    notification = await _link_notification(env)
    assert SECRET not in json.dumps(notification.payload)

    data = await _approve(env, notification, "approve")

    assert data == {
        "credential_id": "mail",
        "credential_label": "Mail",
        "credential_kind": "username_password",
    }
    row = await _row(env)
    assert row.source == "vaultwarden"
    assert row.external_ref == {"connection_id": "home", "item_id": env.item_id}
    agent = _agent()
    grant_credential_to_agent_definition(agent, "mail", kind="username_password")
    resolved = await env.provider.resolve_ref(
        "$credential:mail.password", agent=agent, user_email=OWNER
    )
    assert resolved.value == SECRET
    listed = await env.provider.list_credentials_for_agent(OWNER, agent)
    assert [(r.credential_id, r.source) for r in listed] == [("mail", "vaultwarden")]


async def test_approving_a_link_keeps_only_the_first_website_as_metadata(env: _Env) -> None:
    item_id = env.server.add(
        env.server.item_key_cipher(
            name="Shop",
            login={"username": "a", "password": "b", "uri": "https://shop.example.org/cart?id=9"},
        )
    )
    env.clock[0] += 31
    notification = SimpleNamespace(
        notification_id="n-shop",
        payload={
            "credential_id": "shop",
            "kind": "username_password",
            "label": "Shop",
            "required_fields": [],
            "link": {
                "connection_id": "home",
                "item_id": item_id,
                "item_name": "Shop",
                "item_type": "login",
                "field_names": ["password", "username"],
            },
        },
    )

    await _approve(env, notification, "approve")

    assert (await _row(env, "shop")).metadata_json == {
        "origin": "https://shop.example.org",
        "domain": "shop.example.org",
    }


async def test_denying_or_cancelling_a_link_creates_nothing(env: _Env) -> None:
    notification = await _link_notification(env)

    for decision in ("deny", "cancel"):
        data = await _approve(env, notification, decision)
        assert data == {}

    assert not await env.provider.credential_exists("mail", OWNER)


async def test_approving_a_link_over_an_existing_id_is_a_rejected_resolution(env: _Env) -> None:
    await _link(env, "mail", external_ref={"connection_id": "home", "item_id": "another-item"})
    notification = await _link_notification(env)

    with pytest.raises(ValueError, match="already exists"):
        await _approve(env, notification, "approve")

    assert (await _row(env)).version == 1


async def test_retrying_an_approval_after_the_link_committed_succeeds_both_times(
    env: _Env,
) -> None:
    notification = await _link_notification(env)
    results = [await _approve(env, notification, "approve") for _ in range(2)]

    assert (
        results[0]
        == results[1]
        == {
            "credential_id": "mail",
            "credential_label": "Mail",
            "credential_kind": "username_password",
        }
    )
    async with env.session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(CredentialRow).where(CredentialRow.source == "vaultwarden")
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1


async def test_approving_a_link_after_the_item_disappeared_is_a_rejected_resolution(
    env: _Env,
) -> None:
    notification = await _link_notification(env)
    env.server.ciphers.clear()
    env.server.revision += 1
    env.clock[0] += 31

    with pytest.raises(ValueError, match="missing"):
        await _approve(env, notification, "approve")

    assert not await env.provider.credential_exists("mail", OWNER)
