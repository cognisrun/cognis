"""Credential-writing notification resolutions on a real database.

Every credential write must run only under an atomically claimed notification,
and the grant only after the resolved transition. Tests use synthetic values and
synchronization events instead of sleeps.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import schema as sa_schema
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

import cognis.core.credential_grants as grants_module
from cognis.core.agent_loop import PauseWaiter
from cognis.core.notification_resolution import resolve_credential_notification
from cognis.core.notifications import NotificationService
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.credentials.external import VaultwardenCredentialSource
from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
from cognis.store.database import create_session_factory
from cognis.store.models import Base, CredentialRow, NotificationRow
from cognis.store.queries import create_agent, create_user, get_agent, update_agent
from tests.unit.store_connections import add_store_connection
from tests.unit.vaultwarden_fake import FakeServer

OWNER = "owner@example.com"
SECRET = "synthetic-secret-value-42"
RESPONSE = f"alice@example.com:{SECRET}"
REQUEST_PAYLOAD: dict[str, Any] = {
    "credential_id": "portal-login",
    "kind": "username_password",
    "label": "Portal login",
    "scope": "user",
    "agent_id": "agent-1",
    "required_fields": ["username", "password"],
}


class CountingCredentials:
    """Real encrypted provider that counts and can fail its in-transaction write."""

    def __init__(self, inner: EncryptedDBCredentialsProvider) -> None:
        self.inner = inner
        self.calls = 0
        self.link_calls = 0
        self.fail_with: Exception | None = None
        # Runs once, just before the in-transaction insert is flushed: a competing writer.
        self.before_insert: Any = None

    async def describe_external_item(self, *args: Any, **kwargs: Any) -> Any:
        return await self.inner.describe_external_item(*args, **kwargs)

    def prepare_external_link(self, **kwargs: Any) -> Any:
        return self.inner.prepare_external_link(**kwargs)

    async def require_store_connection(self, *args: Any, **kwargs: Any) -> None:
        await self.inner.require_store_connection(*args, **kwargs)

    def _arm_before_insert(self, session: Any) -> None:
        hook, self.before_insert = self.before_insert, None
        if hook is None:
            return
        flush = session.flush

        async def flush_after_hook(*args: Any, **kwargs: Any) -> None:
            session.flush = flush
            await hook()
            await flush(*args, **kwargs)

        session.flush = flush_after_hook

    async def link_prepared_credential(self, session: Any, prepared: Any) -> Any:
        self.link_calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        self._arm_before_insert(session)
        return await self.inner.link_prepared_credential(session, prepared)

    def prepare_credential_write(self, **kwargs: Any) -> Any:
        return self.inner.prepare_credential_write(**kwargs)

    def prepare_auth_challenge_response_write(self, **kwargs: Any) -> Any:
        return self.inner.prepare_auth_challenge_response_write(**kwargs)

    async def upsert_prepared_credential(self, session: Any, prepared: Any) -> Any:
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        self._arm_before_insert(session)
        return await self.inner.upsert_prepared_credential(session, prepared)


class HookedService(NotificationService):
    """Pauses the first fenced resolution between its claim and its transaction."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.claimed = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self._hold_armed = False

    def hold_next(self) -> None:
        self.claimed.clear()
        self.release.clear()
        self._hold_armed = True

    async def resolve(self, *args: Any, prepare_resolution: Any = None, **kwargs: Any) -> bool:
        if prepare_resolution is not None and self._hold_armed:
            self._hold_armed = False
            original = prepare_resolution

            async def held() -> Any:
                prepared = await original()
                self.claimed.set()
                await self.release.wait()
                return prepared

            prepare_resolution = held
        return await super().resolve(*args, prepare_resolution=prepare_resolution, **kwargs)


LINK_PAYLOAD: dict[str, Any] = {
    "credential_id": "vault-mail",
    "kind": "username_password",
    "label": "Mail",
    "scope": "user",
    "agent_id": None,
    "origin_agent_id": "agent-1",
    "required_fields": [],
    "link": {
        "connection_id": "home",
        "item_id": "",
        "item_name": "Mail",
        "item_type": "login",
        "field_names": ["password", "username"],
    },
}


@dataclass
class Harness:
    service: HookedService
    sessions: Any
    credentials: CountingCredentials
    item_id: str = ""
    _created: int = field(default=0)

    async def create_link(self, **overrides: Any) -> Any:
        link = {**LINK_PAYLOAD["link"], "item_id": self.item_id}
        return await self.create(payload={**LINK_PAYLOAD, "link": link, **overrides})

    async def create(
        self, notification_type: str = "credential_request", payload: dict[str, Any] | None = None
    ) -> Any:
        self._created += 1
        return await self.service.create(
            notification_id=f"notif-{self._created}-{uuid.uuid4().hex[:6]}",
            notification_type=notification_type,
            user_email=OWNER,
            conversation_id="conv-1",
            payload=dict(REQUEST_PAYLOAD if payload is None else payload),
        )

    async def resolve(self, notification: Any, decision: str, **kwargs: Any) -> bool:
        return await resolve_credential_notification(
            service=self.service,
            notification=notification,
            decision=decision,
            user_email=OWNER,
            credentials_provider=self.credentials,
            **kwargs,
        )

    async def row(self, notification_id: str) -> NotificationRow:
        async with self.sessions() as db:
            row = await db.get(NotificationRow, notification_id)
            assert row is not None
            return row

    async def credential_rows(self) -> list[CredentialRow]:
        async with self.sessions() as db:
            # The vault account behind the test connection is not what these tests count.
            query = select(CredentialRow).where(CredentialRow.kind != "bitwarden_account")
            return list((await db.execute(query)).scalars())

    async def allowed(self, agent_id: str = "agent-1") -> list[str]:
        async with self.sessions() as db:
            agent = await get_agent(db, agent_id)
            assert agent is not None
            return list((agent.permissions or {}).get("allowed_credentials") or [])


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def harness(request: Any, tmp_path: Path) -> AsyncIterator[Harness]:
    async with _build_harness(request.param, tmp_path) as built:
        yield built


@pytest_asyncio.fixture
async def postgres_harness(tmp_path: Path) -> AsyncIterator[Harness]:
    """Row locks and deadlocks exist only on PostgreSQL."""
    async with _build_harness("postgres", tmp_path) as built:
        yield built


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def link_harness(request: Any, tmp_path: Path) -> AsyncIterator[Harness]:
    async with _build_harness(request.param, tmp_path, vault=True) as built:
        yield built


@pytest_asyncio.fixture
async def postgres_link_harness(tmp_path: Path) -> AsyncIterator[Harness]:
    async with _build_harness("postgres", tmp_path, vault=True) as built:
        yield built


@asynccontextmanager
async def _build_harness(
    backend: str, tmp_path: Path, *, vault: bool = False
) -> AsyncIterator[Harness]:
    admin = None
    schema = f"credential_resolution_{uuid.uuid4().hex}"
    if backend == "postgres":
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
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/resolution.db")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = create_session_factory(engine)
        key_path = tmp_path / "key"
        key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
        async with sessions() as db:
            await create_user(db, email=OWNER, name="Owner", password_hash="unused")
            await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="Agent 1")
            await create_agent(db, agent_id="agent-2", owner_email=OWNER, name="Agent 2")
            await db.commit()
        service = HookedService(
            sessions,
            PauseWaiter(),
            SimpleNamespace(publish=AsyncMock()),
            SimpleNamespace(guardrails=SimpleNamespace(submit_decision=AsyncMock())),
        )
        provider = EncryptedDBCredentialsProvider(sessions, str(key_path))
        item_id = ""
        connections = None
        if vault:
            server = FakeServer()
            item_id = server.add(
                server.item_key_cipher(
                    name="Mail",
                    login={
                        "username": "alice",
                        "password": SECRET,
                        "uri": "https://mail.example.org/in",
                    },
                )
            )
            connections = VaultwardenConnections(
                session_factory=sessions,
                read_account=provider.read_owner_credential,
                replica_id="unit-replica",
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(server.handler)
                ),
            )
            provider.register_external_source(
                "vaultwarden", VaultwardenCredentialSource(connections)
            )
            await add_store_connection(provider, sessions, OWNER, "home")
        try:
            yield Harness(
                service=service,
                sessions=sessions,
                credentials=CountingCredentials(provider),
                item_id=item_id,
            )
        finally:
            if connections is not None:
                await connections.aclose()
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema, cascade=True))
            await admin.dispose()


async def _stale_claim(h: Harness, notification_id: str, decision: str = "approve") -> None:
    """Simulate a resolver that died after claiming (no heartbeat for a minute)."""
    async with h.sessions() as db:
        await db.execute(
            update(NotificationRow)
            .where(NotificationRow.notification_id == notification_id)
            .values(
                status="resolving",
                resolution={"decision": decision, "state": "submitting", "claim_token": "dead"},
                resolved_at=datetime.now(UTC) - timedelta(seconds=120),
                revision=NotificationRow.revision + 1,
            )
        )
        await db.commit()


@pytest.mark.asyncio
async def test_approve_resolves_with_safe_data_then_grants(harness: Harness) -> None:
    created = await harness.create()

    assert await harness.resolve(created, "approve", response=RESPONSE)

    row = await harness.row(created.notification_id)
    assert row.status == "resolved"
    assert row.resolution == {
        "decision": "approve",
        "state": "resolved",
        "credential_id": "portal-login",
        "credential_label": "Portal login",
        "credential_kind": "username_password",
    }
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert [r.credential_id for r in await harness.credential_rows()] == ["portal-login"]
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
async def test_claim_holds_no_input_while_the_write_is_running(harness: Harness) -> None:
    created = await harness.create()
    harness.service.hold_next()
    task = asyncio.create_task(harness.resolve(created, "approve", response=RESPONSE))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)

    claimed = await harness.row(created.notification_id)
    assert claimed.status == "resolving"
    assert SECRET not in json.dumps(claimed.resolution)
    assert set(claimed.resolution) == {"decision", "state", "claim_token"}
    assert await harness.allowed() == []  # the grant never precedes resolved

    harness.service.release.set()
    assert await task


@pytest.mark.asyncio
async def test_deny_during_a_live_claim_loses_and_writes_nothing(harness: Harness) -> None:
    created = await harness.create()
    harness.service.hold_next()
    approve = asyncio.create_task(harness.resolve(created, "approve", response=RESPONSE))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)

    assert not await harness.resolve(created, "deny")
    assert not await harness.resolve(created, "cancel")

    harness.service.release.set()
    assert await approve
    row = await harness.row(created.notification_id)
    assert row.resolution is not None and row.resolution["decision"] == "approve"
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
async def test_approve_after_a_deny_won_writes_nothing(harness: Harness) -> None:
    # The approver read the notification while it was still pending.
    seen_pending = await harness.create()

    assert await harness.resolve(seen_pending, "deny")
    assert not await harness.resolve(seen_pending, "approve", response=RESPONSE)

    assert harness.credentials.calls == 0
    assert await harness.credential_rows() == []
    assert await harness.allowed() == []
    row = await harness.row(seen_pending.notification_id)
    assert row.resolution is not None and row.resolution["decision"] == "deny"


@pytest.mark.asyncio
async def test_concurrent_approve_and_deny_have_exactly_one_winner(harness: Harness) -> None:
    for _ in range(3):
        created = await harness.create()
        before = harness.credentials.calls
        approve, deny = await asyncio.gather(
            harness.resolve(created, "approve", response=RESPONSE),
            harness.resolve(created, "deny"),
        )
        row = await harness.row(created.notification_id)
        assert row.status == "resolved"
        assert [approve, deny].count(True) == 1
        if row.resolution["decision"] == "deny":  # type: ignore[index]
            assert harness.credentials.calls == before
            assert "credential_id" not in row.resolution  # type: ignore[operator]
        else:
            assert harness.credentials.calls == before + 1
            assert row.resolution["credential_id"] == "portal-login"  # type: ignore[index]
    # Whatever the winners were, a denied notification never produced a grant.
    assert await harness.allowed() in ([], ["portal-login"])


@pytest.mark.asyncio
async def test_double_approve_writes_once_and_grants_once(harness: Harness) -> None:
    created = await harness.create()
    harness.service.hold_next()
    first = asyncio.create_task(harness.resolve(created, "approve", response=RESPONSE))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)

    assert not await harness.resolve(created, "approve", response=f"bob@example.com:{SECRET}x")

    harness.service.release.set()
    assert await first
    assert harness.credentials.calls == 1
    assert await harness.allowed() == ["portal-login"]
    rows = await harness.credential_rows()
    assert len(rows) == 1 and rows[0].version == 1


@pytest.mark.asyncio
async def test_replay_returns_recorded_outcome_without_write_or_grant(harness: Harness) -> None:
    created = await harness.create()
    assert await harness.resolve(created, "approve", response=RESPONSE)
    version = (await harness.credential_rows())[0].version
    # The owner removed the grant after the approval.
    async with harness.sessions() as db:
        await update_agent(db, "agent-1", updates={"permissions": {"allowed_credentials": []}})
        await db.commit()

    assert await harness.resolve(created, "approve", response=f"eve@example.com:{SECRET}y")

    assert harness.credentials.calls == 1
    assert (await harness.credential_rows())[0].version == version
    assert await harness.allowed() == []
    assert not await harness.resolve(created, "deny")
    assert not await harness.resolve(created, "cancel")
    row = await harness.row(created.notification_id)
    assert row.resolution is not None and row.resolution["decision"] == "approve"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("storage down"), ValueError("bad input")])
async def test_write_failure_releases_the_claim_and_a_retry_succeeds(
    harness: Harness, failure: Exception
) -> None:
    created = await harness.create()
    harness.credentials.fail_with = failure

    with pytest.raises(type(failure)):
        await harness.resolve(created, "approve", response=RESPONSE)

    row = await harness.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    assert await harness.credential_rows() == []
    assert await harness.allowed() == []

    harness.credentials.fail_with = None
    assert await harness.resolve(created, "approve", response=RESPONSE)
    assert (await harness.row(created.notification_id)).status == "resolved"
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
async def test_invalid_input_is_a_value_error_and_leaves_the_notification_pending(
    harness: Harness,
) -> None:
    created = await harness.create()

    with pytest.raises(ValueError, match="missing required fields"):
        await harness.resolve(created, "approve", response_payload={"username": "alice"})

    assert (await harness.row(created.notification_id)).status == "pending"
    assert harness.credentials.calls == 0


@pytest.mark.asyncio
async def test_service_never_approves_a_credential_notification_without_the_write(
    harness: Harness,
) -> None:
    created = await harness.create()
    await _stale_claim(harness, created.notification_id)

    # The stale-claim takeover of a waiter calls resolve without a factory.
    assert not await harness.service.resolve(
        created.notification_id, "approve", {}, user_email=OWNER
    )

    row = await harness.row(created.notification_id)
    assert row.status == "resolving"
    assert await harness.credential_rows() == []
    assert await harness.allowed() == []


@pytest.mark.asyncio
async def test_stale_claim_takeover_runs_the_write_for_an_approval(harness: Harness) -> None:
    created = await harness.create()
    await _stale_claim(harness, created.notification_id)

    assert await harness.resolve(created, "approve", response=RESPONSE)

    row = await harness.row(created.notification_id)
    assert row.status == "resolved"
    assert row.resolution is not None and row.resolution["credential_id"] == "portal-login"
    assert harness.credentials.calls == 1
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
async def test_deny_resolves_a_stale_approval_claim_as_denied(harness: Harness) -> None:
    created = await harness.create()
    await _stale_claim(harness, created.notification_id)

    assert await harness.resolve(created, "deny")

    row = await harness.row(created.notification_id)
    assert row.status == "resolved"
    assert row.resolution == {"decision": "deny", "state": "resolved"}
    assert harness.credentials.calls == 0
    assert await harness.allowed() == []


async def _stored_username(harness: Harness) -> str:
    rows = await harness.credential_rows()
    assert len(rows) == 1
    payload = harness.credentials.inner._decrypt_payload(rows[0].encrypted_payload)
    return str(payload["username"])


@pytest.mark.asyncio
async def test_crash_between_claim_and_transaction_writes_nothing(harness: Harness) -> None:
    created = await harness.create()
    harness.service.hold_next()
    crashed = asyncio.create_task(harness.resolve(created, "approve", response=RESPONSE))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)

    crashed.cancel()  # the resolver dies after its claim and before its transaction
    with pytest.raises(asyncio.CancelledError):
        await crashed

    row = await harness.row(created.notification_id)
    assert row.status == "resolving"
    assert harness.credentials.calls == 0
    assert await harness.credential_rows() == []
    assert await harness.allowed() == []
    # The stale claim is then taken over by the next request, which writes once.
    await _stale_claim(harness, created.notification_id)
    assert await harness.resolve(created, "approve", response=RESPONSE)
    assert harness.credentials.calls == 1
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
async def test_old_owner_resuming_after_a_takeover_writes_and_grants_nothing(
    harness: Harness,
) -> None:
    created = await harness.create()
    harness.service.hold_next()
    old_owner = asyncio.create_task(
        harness.resolve(created, "approve", response=f"old-owner@example.com:{SECRET}")
    )
    await asyncio.wait_for(harness.service.claimed.wait(), 5)
    await _stale_claim(harness, created.notification_id)  # its heartbeat stopped long ago

    assert await harness.resolve(created, "approve", response=f"new-owner@example.com:{SECRET}")
    harness.service.release.set()

    # The old owner learns the recorded outcome; its own transaction wrote nothing.
    assert await old_owner
    assert harness.credentials.calls == 1
    assert await _stored_username(harness) == "new-owner@example.com"
    assert await harness.allowed() == ["portal-login"]
    row = await harness.row(created.notification_id)
    assert row.status == "resolved" and row.revision == 5


@pytest.mark.asyncio
async def test_old_owner_cannot_override_a_takeover_that_denied(harness: Harness) -> None:
    created = await harness.create()
    harness.service.hold_next()
    old_owner = asyncio.create_task(harness.resolve(created, "approve", response=RESPONSE))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)
    await _stale_claim(harness, created.notification_id)

    assert await harness.resolve(created, "deny")
    harness.service.release.set()

    assert not await old_owner
    assert harness.credentials.calls == 0
    assert await harness.credential_rows() == []
    assert await harness.allowed() == []


@pytest.mark.asyncio
async def test_a_failed_grant_rolls_back_the_resolution_and_the_credential(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = await harness.create()

    async def failing_grant(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("grant failed")

    monkeypatch.setattr(
        "cognis.core.notification_resolution.grant_credential_to_agent", failing_grant
    )
    with pytest.raises(RuntimeError, match="grant failed"):
        await harness.resolve(created, "approve", response=RESPONSE)

    row = await harness.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)  # never resolved
    assert await harness.credential_rows() == []  # the credential rolled back with it
    monkeypatch.undo()
    assert await harness.resolve(created, "approve", response=RESPONSE)
    assert await harness.allowed() == ["portal-login"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload_agent", "origin_agent", "granted"),
    [
        (None, "agent-1", {"agent-1": True, "agent-2": False}),
        ("agent-1", "agent-1", {"agent-1": True, "agent-2": False}),
        ("agent-2", "agent-1", {"agent-1": True, "agent-2": True}),
        ("agent-2", None, {"agent-1": False, "agent-2": True}),
        ("agent-foreign", "agent-1", {"agent-1": True, "agent-2": False}),
    ],
)
async def test_grants_cover_the_requester_and_the_payload_agent(
    harness: Harness,
    payload_agent: str | None,
    origin_agent: str | None,
    granted: dict[str, bool],
) -> None:
    payload = {k: v for k, v in REQUEST_PAYLOAD.items() if k != "agent_id"}
    if payload_agent is not None:
        payload["agent_id"] = payload_agent
    if origin_agent is not None:
        payload["origin_agent_id"] = origin_agent
    created = await harness.create(payload=payload)

    assert await harness.resolve(created, "approve", response=RESPONSE)

    for agent_id, expected in granted.items():
        assert (await harness.allowed(agent_id) == ["portal-login"]) is expected
    row = await harness.row(created.notification_id)
    assert row.resolution is not None and "agent" not in json.dumps(row.resolution)


@pytest.mark.asyncio
async def test_auth_challenge_keeps_the_response_out_of_notification_data(
    harness: Harness,
) -> None:
    created = await harness.create(
        "auth_challenge", {"kind": "otp_code", "required_fields": ["code"]}
    )
    harness.service.hold_next()
    task = asyncio.create_task(harness.resolve(created, "continue", response=SECRET))
    await asyncio.wait_for(harness.service.claimed.wait(), 5)
    claimed = await harness.row(created.notification_id)
    assert SECRET not in json.dumps(claimed.resolution)
    assert not await harness.resolve(created, "cancel")
    assert not await harness.resolve(created, "continue", response=SECRET)
    harness.service.release.set()
    assert await task

    row = await harness.row(created.notification_id)
    assert row.resolution == {
        "decision": "continue",
        "state": "resolved",
        "response_ref": f"$credential:challenge_{created.notification_id}.value",
        "challenge_completed": True,
    }
    assert harness.credentials.calls == 1
    assert await harness.allowed() == []  # a challenge response is never granted
    # Replay: recorded outcome, no second write.
    assert await harness.resolve(created, "continue", response=SECRET)
    assert harness.credentials.calls == 1
    assert not await harness.resolve(created, "cancel")


@pytest.mark.asyncio
async def test_resolved_challenge_answer_cannot_be_replaced_by_an_ordinary_write(
    harness: Harness,
) -> None:
    from cognis.core.tool_router import ToolRouter
    from cognis.models.agent import AgentDefinition, AgentPermissions
    from cognis.models.session import SessionModel
    from cognis.models.tool import NativeToolDefinition as ToolDefinition
    from cognis.models.tool import Permission, ToolCall, ToolResult, ToolSource
    from cognis.tools.registry import RegisteredTool, ToolRegistry

    created = await harness.create(
        "auth_challenge", {"kind": "otp_code", "required_fields": ["code"]}
    )
    assert await harness.resolve(created, "continue", response=SECRET)
    credential_id = f"challenge_{created.notification_id}"
    provider = harness.credentials.inner

    with pytest.raises(ValueError, match="reserved"):
        await provider.upsert_credential(
            credential_id=credential_id,
            user_email=OWNER,
            kind="text",
            label="replaced",
            payload={"value": "replaced-value-0000"},
        )
    with pytest.raises(ValueError, match="reserved"):
        await provider.upsert_credential(
            credential_id="lookalike",
            user_email=OWNER,
            kind="text",
            label="lookalike",
            payload={"value": "replaced-value-0000"},
            metadata={"ephemeral": True, "notification_id": created.notification_id},
        )
    request = await harness.create(
        "credential_request", {**REQUEST_PAYLOAD, "credential_id": credential_id}
    )
    with pytest.raises(ValueError, match="reserved"):
        await harness.resolve(request, "approve", response=RESPONSE)
    assert [row.credential_id for row in await harness.credential_rows()] == [credential_id]

    class _Executor:
        executor_id = "exec-a"
        executor_type = "local"

        def __init__(self) -> None:
            self.calls: list[ToolCall] = []

        async def tool_execute(self, tool_call: ToolCall, *_: Any, **__: Any) -> ToolResult:
            self.calls.append(tool_call)
            return ToolResult(output="typed")

    registry = ToolRegistry()
    registry.register(
        RegisteredTool(
            definition=ToolDefinition(
                name="browser_type",
                description="type",
                parameters={"type": "object", "properties": {}},
                source=ToolSource(type="local_mcp", server_name="browser", raw_tool_name="type"),
            )
        )
    )
    executor = _Executor()
    router = ToolRouter(
        guardrails=SimpleNamespace(
            evaluate=AsyncMock(
                return_value=SimpleNamespace(
                    decision="approve",
                    reasoning=None,
                    risk=None,
                    path=None,
                    latency_ms=0,
                    call_id="eval-1",
                )
            )
        ),
        non_bypassable_patterns=[],
        credentials_provider=provider,
        notification_service=harness.service,
    )

    result = await router.execute(
        ToolCall(
            call_id="type-otp",
            name="browser_type",
            arguments={"value_ref": f"$credential:{credential_id}.value"},
        ),
        SessionModel(
            session_id="session-1",
            conversation_id="conv-1",
            user_email=OWNER,
            agent_id="agent-1",
        ),
        AgentDefinition(
            agent_id="agent-1",
            owner_email=OWNER,
            name="Agent 1",
            tools={},
            permissions=AgentPermissions(tool_permissions={"*": Permission.ALLOW}),
        ),
        registry,
        executor,
    )

    assert result.is_error is False
    assert executor.calls[0].arguments["value"] == SECRET


@pytest.mark.asyncio
async def test_auth_challenge_deny_wins_over_late_response(harness: Harness) -> None:
    created = await harness.create(
        "auth_challenge", {"kind": "otp_code", "required_fields": ["code"]}
    )

    assert await harness.resolve(created, "cancel")
    assert not await harness.resolve(created, "continue", response=SECRET)

    assert harness.credentials.calls == 0
    assert await harness.credential_rows() == []
    row = await harness.row(created.notification_id)
    assert row.resolution == {
        "decision": "cancel",
        "state": "resolved",
        "challenge_completed": False,
    }


class _Rendezvous:
    """Holds each grant write until its peer reached its own, bounded by a timeout.

    With correct locking the peer is blocked on a row lock and never arrives, so the
    wait ends by timeout and the holder proceeds. Without it both arrive with stale
    reads or with one lock each.
    """

    def __init__(self, real: Any, peers: int = 2, timeout: float = 1.0) -> None:
        self.real = real
        self.peers = peers
        self.timeout = timeout
        self.arrived: set[int] = set()
        self.all_arrived = asyncio.Event()

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        task = asyncio.current_task()
        assert task is not None
        self.arrived.add(id(task))
        if len(self.arrived) >= self.peers:
            self.all_arrived.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.all_arrived.wait(), self.timeout)
        return await self.real(*args, **kwargs)


async def _concurrent_approvals(
    h: Harness, specs: list[tuple[str, str | None, str | None]]
) -> list[bool]:
    notifications = []
    for credential_id, payload_agent, origin_agent in specs:
        payload = {k: v for k, v in REQUEST_PAYLOAD.items() if k != "agent_id"}
        payload["credential_id"] = credential_id
        if payload_agent is not None:
            payload["agent_id"] = payload_agent
        if origin_agent is not None:
            payload["origin_agent_id"] = origin_agent
        notifications.append(await h.create(payload=payload))
    return list(
        await asyncio.wait_for(
            asyncio.gather(*(h.resolve(n, "approve", response=RESPONSE) for n in notifications)),
            30,
        )
    )


@pytest.mark.asyncio
async def test_swapped_payload_and_requester_agents_neither_deadlock_nor_lose_a_grant(
    postgres_harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "cognis.core.credential_grants.update_agent",
        _Rendezvous(grants_module.update_agent),
    )

    results = await _concurrent_approvals(
        postgres_harness,
        [("cred-a", "agent-1", "agent-2"), ("cred-b", "agent-2", "agent-1")],
    )

    assert results == [True, True]
    for agent_id in ("agent-1", "agent-2"):
        assert sorted(await postgres_harness.allowed(agent_id)) == ["cred-a", "cred-b"]


@pytest.mark.asyncio
async def test_concurrent_approvals_for_one_agent_keep_both_credentials(
    postgres_harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "cognis.core.credential_grants.update_agent",
        _Rendezvous(grants_module.update_agent),
    )

    results = await _concurrent_approvals(
        postgres_harness, [("cred-a", None, "agent-1"), ("cred-b", None, "agent-1")]
    )

    assert results == [True, True]
    assert sorted(await postgres_harness.allowed("agent-1")) == ["cred-a", "cred-b"]


# ---------------------------------------------------------------------------
# Link requests (`request_credential` with `link`) take the same fenced path: the
# row is inserted by the resolved transaction, never by a prepare step.
# ---------------------------------------------------------------------------


async def _link_state(h: Harness, credential_id: str = "vault-mail") -> list[str]:
    return [r.credential_id for r in await h.credential_rows() if r.credential_id == credential_id]


async def _remove_grants(h: Harness) -> None:
    async with h.sessions() as db:
        await update_agent(db, "agent-1", updates={"permissions": {"allowed_credentials": []}})
        await db.commit()


@pytest.mark.asyncio
async def test_link_approval_inserts_the_row_and_grants_the_requester_only(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link(agent_id="agent-2")  # a forged agent_id is never read

    assert await h.resolve(created, "approve")

    row = await h.row(created.notification_id)
    assert row.status == "resolved"
    assert row.resolution == {
        "decision": "approve",
        "state": "resolved",
        "credential_id": "vault-mail",
        "credential_label": "Mail",
        "credential_kind": "username_password",
    }
    [linked] = await h.credential_rows()
    assert (linked.source, linked.scope, linked.agent_id) == ("vaultwarden", "user", None)
    assert linked.external_ref == {"connection_id": "home", "item_id": h.item_id}
    assert linked.metadata_json == {
        "origin": "https://mail.example.org",
        "domain": "mail.example.org",
    }
    assert SECRET not in json.dumps([row.resolution, row.payload])
    assert await h.allowed("agent-1") == ["vault-mail"]
    assert await h.allowed("agent-2") == []


@pytest.mark.asyncio
async def test_link_claim_holds_no_row_and_no_grant_while_preparing(link_harness: Harness) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    task = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)

    claimed = await h.row(created.notification_id)
    assert claimed.status == "resolving"
    assert set(claimed.resolution) == {"decision", "state", "claim_token"}  # type: ignore[arg-type]
    assert await h.credential_rows() == []  # the link is inserted by the resolved transaction
    assert await h.allowed() == []

    h.service.release.set()
    assert await task
    assert await _link_state(h) == ["vault-mail"]


@pytest.mark.asyncio
async def test_link_approve_after_a_deny_won_links_and_grants_nothing(
    link_harness: Harness,
) -> None:
    h = link_harness
    seen_pending = await h.create_link()

    assert await h.resolve(seen_pending, "deny")
    assert not await h.resolve(seen_pending, "approve")

    assert h.credentials.link_calls == 0
    assert await h.credential_rows() == []
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_link_deny_during_a_live_claim_loses_and_the_approval_links_once(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    approve = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)

    assert not await h.resolve(created, "deny")

    h.service.release.set()
    assert await approve
    row = await h.row(created.notification_id)
    assert row.resolution is not None and row.resolution["decision"] == "approve"
    assert await _link_state(h) == ["vault-mail"]
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_concurrent_link_approve_and_deny_have_exactly_one_winner(
    link_harness: Harness,
) -> None:
    h = link_harness
    for index in range(3):
        credential_id = f"vault-mail-{index}"
        created = await h.create_link(credential_id=credential_id)
        before = h.credentials.link_calls
        approve, deny = await asyncio.gather(
            h.resolve(created, "approve"), h.resolve(created, "deny")
        )
        row = await h.row(created.notification_id)
        assert row.status == "resolved"
        assert [approve, deny].count(True) == 1
        if row.resolution["decision"] == "deny":  # type: ignore[index]
            assert h.credentials.link_calls == before
            assert await _link_state(h, credential_id) == []
        else:
            assert h.credentials.link_calls == before + 1
            assert await _link_state(h, credential_id) == [credential_id]
    # Only an approved link was ever granted.
    granted = set(await h.allowed())
    linked = {r.credential_id for r in await h.credential_rows()}
    assert granted == linked


@pytest.mark.asyncio
async def test_link_double_approve_links_once_and_grants_once(link_harness: Harness) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    first = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)

    assert not await h.resolve(created, "approve")

    h.service.release.set()
    assert await first
    assert h.credentials.link_calls == 1
    assert await _link_state(h) == ["vault-mail"]
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_link_replay_after_the_grant_was_removed_links_and_grants_nothing(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    assert await h.resolve(created, "approve")
    await _remove_grants(h)
    # The owner also removed the link row; a replay must not bring either back.
    async with h.sessions() as db:
        linked = select(CredentialRow).where(CredentialRow.source == "vaultwarden")
        for row in (await db.execute(linked)).scalars():
            await db.delete(row)
        await db.commit()

    assert await h.resolve(created, "approve")

    assert h.credentials.link_calls == 1
    assert await h.credential_rows() == []
    assert await h.allowed() == []
    assert not await h.resolve(created, "deny")
    row = await h.row(created.notification_id)
    assert row.resolution is not None and row.resolution["decision"] == "approve"


@pytest.mark.asyncio
async def test_link_old_owner_resuming_after_a_takeover_links_and_grants_nothing_more(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    old_owner = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)
    await _stale_claim(h, created.notification_id)  # its heartbeat stopped long ago

    assert await h.resolve(created, "approve")  # the takeover links and grants
    await _remove_grants(h)
    h.service.release.set()

    assert await old_owner  # it learns the recorded outcome
    assert h.credentials.link_calls == 1  # its own transaction never reached the write
    assert await _link_state(h) == ["vault-mail"]
    assert await h.allowed() == []  # and did not grant again


@pytest.mark.asyncio
async def test_link_old_owner_cannot_override_a_takeover_that_denied(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    old_owner = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)
    await _stale_claim(h, created.notification_id)

    assert await h.resolve(created, "deny")
    h.service.release.set()

    assert not await old_owner
    assert h.credentials.link_calls == 0
    assert await h.credential_rows() == []
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_link_crash_between_claim_and_transaction_writes_nothing(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    crashed = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)

    crashed.cancel()
    with pytest.raises(asyncio.CancelledError):
        await crashed

    assert (await h.row(created.notification_id)).status == "resolving"
    assert h.credentials.link_calls == 0
    assert await h.credential_rows() == []
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_link_failed_grant_rolls_back_the_row_and_the_resolution(
    link_harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = link_harness
    created = await h.create_link()

    async def failing_grant(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("grant failed")

    monkeypatch.setattr(
        "cognis.core.notification_resolution.grant_credential_to_agent", failing_grant
    )
    with pytest.raises(RuntimeError, match="grant failed"):
        await h.resolve(created, "approve")

    row = await h.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    assert await h.credential_rows() == []
    monkeypatch.undo()
    assert await h.resolve(created, "approve")
    assert await _link_state(h) == ["vault-mail"]
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_link_over_an_existing_credential_is_rejected_and_releases_the_claim(
    link_harness: Harness,
) -> None:
    h = link_harness
    await h.credentials.inner.upsert_credential(
        credential_id="vault-mail",
        user_email=OWNER,
        kind="token",
        label="Typed by hand",
        payload={"token": "typed"},
    )
    created = await h.create_link()

    with pytest.raises(ValueError, match="already exists"):
        await h.resolve(created, "approve")

    row = await h.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    [existing] = await h.credential_rows()
    assert (existing.source, existing.label, existing.version) == ("builtin", "Typed by hand", 1)
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_link_that_lost_the_insert_race_to_the_same_link_still_grants(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    task = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)
    # The same link appears between the prepare step and the resolved transaction.
    await h.credentials.inner.link_external_credential(
        credential_id="vault-mail",
        user_email=OWNER,
        source="vaultwarden",
        external_ref={"connection_id": "home", "item_id": h.item_id},
        kind="username_password",
        label="Mail",
    )

    h.service.release.set()
    assert await task
    assert await _link_state(h) == ["vault-mail"]
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_link_that_lost_the_insert_race_to_another_credential_is_rejected(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link()
    h.service.hold_next()
    task = asyncio.create_task(h.resolve(created, "approve"))
    await asyncio.wait_for(h.service.claimed.wait(), 5)
    await h.credentials.inner.upsert_credential(
        credential_id="vault-mail",
        user_email=OWNER,
        kind="token",
        label="Typed by hand",
        payload={"token": "typed"},
    )

    h.service.release.set()
    with pytest.raises(ValueError, match="already exists"):
        await task

    row = await h.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    [existing] = await h.credential_rows()
    assert existing.source == "builtin"
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_a_typed_value_cannot_overwrite_a_linked_row_and_the_claim_is_released(
    link_harness: Harness,
) -> None:
    h = link_harness
    link = await h.create_link()
    assert await h.resolve(link, "approve")
    typed = await h.create(
        payload={**REQUEST_PAYLOAD, "credential_id": "vault-mail", "agent_id": "agent-2"}
    )

    with pytest.raises(ValueError, match="external source"):
        await h.resolve(typed, "approve", response=RESPONSE)

    row = await h.row(typed.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    [linked] = await h.credential_rows()
    assert (linked.source, linked.version) == ("vaultwarden", 1)
    assert await h.allowed("agent-2") == []


@pytest.mark.asyncio
async def test_link_to_a_vanished_item_is_rejected_before_any_write(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link(
        link={**LINK_PAYLOAD["link"], "item_id": "00000000-0000-4000-8000-0000000000ff"}
    )

    with pytest.raises(ValueError):
        await h.resolve(created, "approve")

    assert (await h.row(created.notification_id)).status == "pending"
    assert h.credentials.link_calls == 0
    assert await h.credential_rows() == []
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_link_with_a_non_canonical_credential_id_is_rejected_before_any_write(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create_link(credential_id=" vault-mail ")

    with pytest.raises(ValueError, match="Credential ID"):
        await h.resolve(created, "approve")

    assert (await h.row(created.notification_id)).status == "pending"
    assert await h.credential_rows() == []
    assert await h.allowed() == []


async def _wait_for_a_lock_wait(h: Harness) -> None:
    """Block until another session of this database waits on a row or transaction lock."""
    async with h.sessions() as db:
        for _ in range(500):
            waiting = (
                await db.execute(
                    text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
                )
            ).scalar_one()
            if waiting:
                return
            await asyncio.sleep(0.01)
    raise AssertionError("no session waited for the competing insert")


def _prepared_link(h: Harness, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "credential_id": "vault-mail",
        "user_email": OWNER,
        "source": "vaultwarden",
        "external_ref": {"connection_id": "home", "item_id": h.item_id},
        "kind": "username_password",
        "label": "Mail",
    }
    return h.credentials.inner.prepare_external_link(**{**arguments, **overrides})


@pytest.mark.asyncio
@pytest.mark.parametrize("same_link", [True, False])
async def test_concurrent_link_inserts_of_one_id_keep_the_loser_transaction_usable(
    postgres_link_harness: Harness, same_link: bool
) -> None:
    h = postgres_link_harness
    inner = h.credentials.inner
    winner = _prepared_link(h)
    loser = (
        _prepared_link(h)
        if same_link
        else _prepared_link(
            h,
            external_ref={
                "connection_id": "home",
                "item_id": "00000000-0000-4000-8000-0000000000aa",
            },
        )
    )
    async with h.sessions() as first, h.sessions() as second:
        await first.begin()
        await second.begin()
        await inner.link_prepared_credential(first, winner)  # inserted, not yet committed
        competing = asyncio.create_task(inner.link_prepared_credential(second, loser))
        await _wait_for_a_lock_wait(h)  # the second insert waits on the first one's row
        await first.commit()

        if same_link:
            record = await competing
            assert record.credential_id == "vault-mail"
        else:
            with pytest.raises(CredentialAccessError) as excinfo:
                await competing
            assert excinfo.value.code == "credential_already_exists"
        # The failed insert must not have aborted the surrounding transaction.
        assert (await second.execute(text("SELECT 1"))).scalar_one() == 1
        await second.commit()
    [row] = await h.credential_rows()
    assert row.external_ref == {"connection_id": "home", "item_id": h.item_id}


async def _link_competitor(h: Harness) -> None:
    await h.credentials.inner.link_external_credential(
        credential_id="vault-mail",
        user_email=OWNER,
        source="vaultwarden",
        external_ref={"connection_id": "home", "item_id": h.item_id},
        kind="username_password",
        label="Mail",
    )


async def _builtin_competitor(h: Harness) -> None:
    await h.credentials.inner.upsert_credential(
        credential_id="vault-mail",
        user_email=OWNER,
        kind="token",
        label="Typed by hand",
        payload={"token": "typed"},
    )


@pytest.mark.asyncio
async def test_a_link_that_wins_the_insert_race_against_a_builtin_approval_is_a_rejection(
    postgres_link_harness: Harness,
) -> None:
    h = postgres_link_harness
    created = await h.create(payload={**REQUEST_PAYLOAD, "credential_id": "vault-mail"})
    h.credentials.before_insert = lambda: _link_competitor(h)

    with pytest.raises(ValueError, match="external source"):  # the transports answer 400
        await h.resolve(created, "approve", response=RESPONSE)

    row = await h.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)  # the claim was released
    [linked] = await h.credential_rows()
    assert (linked.source, linked.label, linked.version) == ("vaultwarden", "Mail", 1)
    assert await h.allowed("agent-1") == [] and await h.allowed("agent-2") == []


@pytest.mark.asyncio
async def test_a_builtin_credential_that_wins_the_insert_race_against_a_link_approval_is_a_rejection(
    postgres_link_harness: Harness,
) -> None:
    h = postgres_link_harness
    created = await h.create_link()
    h.credentials.before_insert = lambda: _builtin_competitor(h)

    with pytest.raises(ValueError, match="already exists"):
        await h.resolve(created, "approve")

    row = await h.row(created.notification_id)
    assert (row.status, row.resolution) == ("pending", None)
    [existing] = await h.credential_rows()
    assert (existing.source, existing.label, existing.version) == ("builtin", "Typed by hand", 1)
    assert await h.allowed() == []


@pytest.mark.asyncio
async def test_a_builtin_that_wins_the_insert_race_against_a_builtin_approval_is_updated_once(
    postgres_link_harness: Harness,
) -> None:
    h = postgres_link_harness
    created = await h.create(payload={**REQUEST_PAYLOAD, "credential_id": "vault-mail"})
    h.credentials.before_insert = lambda: _builtin_competitor(h)

    assert await h.resolve(created, "approve", response=RESPONSE)

    [row] = await h.credential_rows()
    assert (row.source, row.version) == ("builtin", 2)
    assert await _stored_username(h) == "alice@example.com"
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_the_resolution_reports_the_label_of_an_idempotently_stored_builtin_row(
    link_harness: Harness,
) -> None:
    h = link_harness
    created = await h.create()
    await h.credentials.inner.upsert_credential(
        credential_id="portal-login",
        user_email=OWNER,
        kind="username_password",
        label="Original label",
        payload={"username": "first", "password": "first"},
        metadata={"idempotency_key": created.notification_id},
    )

    assert await h.resolve(created, "approve", response=RESPONSE)

    row = await h.row(created.notification_id)
    assert row.resolution is not None
    assert row.resolution["credential_label"] == "Original label"
    assert row.resolution["credential_kind"] == "username_password"
    [stored] = await h.credential_rows()
    assert (stored.label, stored.version) == ("Original label", 1)


@pytest.mark.asyncio
async def test_the_resolution_reports_the_label_of_an_identical_existing_link(
    link_harness: Harness,
) -> None:
    h = link_harness
    await _link_competitor(h)  # labelled "Mail"
    created = await h.create_link(label="Another label")

    assert await h.resolve(created, "approve")

    row = await h.row(created.notification_id)
    assert row.resolution is not None
    assert row.resolution["credential_label"] == "Mail"
    assert await h.allowed() == ["vault-mail"]


@pytest.mark.asyncio
async def test_prepared_writes_refuse_a_session_without_an_outer_transaction(
    link_harness: Harness,
) -> None:
    h = link_harness
    inner = h.credentials.inner
    prepared_builtin = inner.prepare_credential_write(
        credential_id="plain",
        user_email=OWNER,
        kind="token",
        label="Plain",
        payload={"token": "t"},
    )
    async with h.sessions() as session:
        with pytest.raises(RuntimeError, match="outer transaction"):
            await inner.upsert_prepared_credential(session, prepared_builtin)
        with pytest.raises(RuntimeError, match="outer transaction"):
            await inner.link_prepared_credential(session, _prepared_link(h))
    assert await h.credential_rows() == []
