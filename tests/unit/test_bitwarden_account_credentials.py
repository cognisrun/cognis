"""The ``bitwarden_account`` credential: user-only, never usable or assignable by an agent."""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from cognis.core.agent_loop import PauseWaiter
from cognis.core.agent_management import (
    AgentManagementDependencies,
    AgentManagementError,
    handle_agent_management_action,
)
from cognis.core.credential_grants import (
    CredentialGrantError,
    grant_credential_to_agent,
    grant_credential_to_agent_definition,
    update_credential_assignment,
)
from cognis.core.notification_resolution import resolve_credential_notification
from cognis.core.notifications import NotificationService
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Agent, Base, CredentialRow
from cognis.store.queries import (
    create_agent,
    create_user,
    get_agent,
    update_agent,
    upsert_system_agent_override,
)
from cognis.tools.builtin.workflow import REQUEST_CREDENTIAL_TOOL

ALICE = "alice@example.org"
BOB = "bob@example.org"
ACCOUNT = {
    "email": "vault-owner@example.org",
    "client_id": "user.0000",
    "client_secret": "client-secret-value",
    "master_password": "master-password-value",
}


class _Env(SimpleNamespace):
    provider: EncryptedDBCredentialsProvider
    factory: Any


@pytest_asyncio.fixture
async def env(tmp_path: Path) -> AsyncIterator[_Env]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'accounts.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    key_path = tmp_path / "key"
    key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
    provider = EncryptedDBCredentialsProvider(factory, str(key_path))
    async with factory() as session:
        for email in (ALICE, BOB):
            await create_user(session, email=email, name=email, password_hash="hash", role="user")
        for agent_id, owner in (("agent-1", ALICE), ("agent-2", ALICE), ("bobs-agent", BOB)):
            await create_agent(session, agent_id=agent_id, owner_email=owner, name=agent_id)
        await session.commit()
    try:
        yield _Env(provider=provider, factory=factory)
    finally:
        await engine.dispose()


async def _account(env: _Env, credential_id: str = "vault", owner: str = ALICE) -> Any:
    return await env.provider.upsert_credential(
        credential_id=credential_id,
        user_email=owner,
        kind="bitwarden_account",
        label="Vault account",
        payload=dict(ACCOUNT),
        user_managed=True,
    )


async def _force_into_allowlist(env: _Env, agent_id: str, credential_id: str) -> None:
    """Simulate a pre-existing grant by writing the JSON directly, bypassing every guard."""

    async with env.factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.agent_id == agent_id)
            .values(permissions={"allowed_credentials": [credential_id]})
        )
        await session.commit()


def _agent(*allowed: str) -> AgentDefinition:
    return AgentDefinition(
        agent_id="agent-1",
        owner_email=ALICE,
        name="Agent",
        permissions=AgentPermissions(allowed_credentials=list(allowed)),
    )


async def test_resolve_ref_refuses_the_account_even_with_a_grant(env: _Env) -> None:
    await _account(env)
    await _force_into_allowlist(env, "agent-1", "vault")

    for ref in ("$credential:vault", "$credential:vault.master_password"):
        with pytest.raises(CredentialAccessError) as excinfo:
            await env.provider.resolve_ref(ref, agent=_agent("vault"), user_email=ALICE)
        assert excinfo.value.code == "credential_not_allowed"
        assert ACCOUNT["master_password"] not in str(excinfo.value)


async def test_reusing_a_granted_id_for_the_account_drops_the_old_grant(env: _Env) -> None:
    await env.provider.upsert_credential(
        credential_id="vault", user_email=ALICE, kind="token", label="Old", payload={"token": "t"}
    )
    await _force_into_allowlist(env, "agent-1", "vault")
    await _force_into_allowlist(env, "bobs-agent", "vault")
    await env.provider.delete_credential("vault", ALICE)

    await _account(env)

    async with env.factory() as session:
        alices = await get_agent(session, "agent-1")
        bobs = await get_agent(session, "bobs-agent")
    assert alices is not None and "vault" not in (alices.permissions or {}).get(
        "allowed_credentials", []
    )
    # Only the owner's agents are touched.
    assert bobs is not None and bobs.permissions == {"allowed_credentials": ["vault"]}


async def test_a_failed_account_write_keeps_neither_the_account_nor_the_cleanup(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _force_into_allowlist(env, "agent-1", "vault")

    def fail_insert(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("insert failed")

    # The write fails after the grant cleanup; the whole transaction must roll back.
    monkeypatch.setattr(EncryptedDBCredentialsProvider, "_row_to_record", fail_insert)
    with pytest.raises(RuntimeError):
        await _account(env)
    monkeypatch.undo()

    assert not await env.provider.credential_exists("vault", ALICE)
    async with env.factory() as session:
        agent = await get_agent(session, "agent-1")
    assert agent is not None and agent.permissions == {"allowed_credentials": ["vault"]}


async def test_agent_listing_hides_the_account_even_with_a_grant(env: _Env) -> None:
    await _account(env)
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="Plain", payload={"token": "t"}
    )

    visible = await env.provider.list_credentials_for_agent(ALICE, _agent("vault", "plain"))
    assert [row.credential_id for row in visible] == ["plain"]
    # The owner still sees it, with field names only.
    owned = {row.credential_id: row for row in await env.provider.list_credentials(ALICE)}
    assert owned["vault"].field_names == sorted(ACCOUNT)


async def test_agent_driven_writes_cannot_create_or_replace_the_account(env: _Env) -> None:
    with pytest.raises(CredentialAccessError) as created:
        await env.provider.upsert_credential(
            credential_id="vault",
            user_email=ALICE,
            kind="bitwarden_account",
            label="Agent made",
            payload=dict(ACCOUNT),
        )
    assert created.value.code == "credential_kind_user_only"
    assert not await env.provider.credential_exists("vault", ALICE)

    await _account(env)
    for kind in ("bitwarden_account", "token"):
        with pytest.raises(CredentialAccessError) as replaced:
            await env.provider.upsert_credential(
                credential_id="vault",
                user_email=ALICE,
                kind=kind,
                label="Overwritten",
                payload={"token": "x"} if kind == "token" else dict(ACCOUNT),
            )
        assert replaced.value.code == "credential_kind_user_only"
    assert (await env.provider.read_owner_credential(ALICE, "vault"))["email"] == ACCOUNT["email"]


async def test_account_payload_and_scope_are_validated(env: _Env) -> None:
    for payload in (
        {**ACCOUNT, "master_password": " "},
        {key: ACCOUNT[key] for key in ("email", "client_id")},
        {**ACCOUNT, "extra": "x"},
    ):
        with pytest.raises(CredentialAccessError) as excinfo:
            await env.provider.upsert_credential(
                credential_id="vault",
                user_email=ALICE,
                kind="bitwarden_account",
                label="Vault",
                payload=payload,
                user_managed=True,
            )
        assert excinfo.value.code == "credential_invalid_payload"
        assert "master-password-value" not in excinfo.value.message
    with pytest.raises(CredentialAccessError) as scoped:
        await env.provider.upsert_credential(
            credential_id="vault",
            user_email=ALICE,
            kind="bitwarden_account",
            label="Vault",
            payload=dict(ACCOUNT),
            scope="agent",
            agent_id="agent-1",
            user_managed=True,
        )
    assert scoped.value.code == "credential_invalid_scope"


async def test_a_new_version_replaces_the_values(env: _Env) -> None:
    first = await _account(env)
    second = await env.provider.upsert_credential(
        credential_id="vault",
        user_email=ALICE,
        kind="bitwarden_account",
        label="Vault account",
        payload={**ACCOUNT, "client_secret": "rotated"},
        user_managed=True,
    )
    assert (first.version, second.version) == (1, 2)
    assert (await env.provider.read_owner_credential(ALICE, "vault"))["client_secret"] == "rotated"


async def test_read_owner_credential_checks_owner_and_kind(env: _Env) -> None:
    await _account(env)
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="Plain", payload={"token": "t"}
    )

    assert await env.provider.read_owner_credential(ALICE, "vault") == ACCOUNT

    with pytest.raises(CredentialAccessError) as foreign:
        await env.provider.read_owner_credential(BOB, "vault")
    assert foreign.value.code == "credential_not_found"
    with pytest.raises(CredentialAccessError) as wrong_kind:
        await env.provider.read_owner_credential(ALICE, "plain")
    assert wrong_kind.value.code == "credential_kind_mismatch"
    with pytest.raises(CredentialAccessError) as other_kind:
        await env.provider.read_owner_credential(ALICE, "vault", kind="token")
    assert other_kind.value.code == "credential_kind_mismatch"
    with pytest.raises(CredentialAccessError) as missing:
        await env.provider.read_owner_credential(ALICE, "nope")
    assert missing.value.code == "credential_not_found"

    assert await env.provider.revoke_credential("vault", ALICE)
    with pytest.raises(CredentialAccessError) as revoked:
        await env.provider.read_owner_credential(ALICE, "vault")
    assert revoked.value.code == "credential_inactive"


def test_request_credential_schema_refuses_the_account_kind() -> None:
    schema = REQUEST_CREDENTIAL_TOOL.parameters
    arguments = {"credential_id": "vault", "kind": "bitwarden_account", "label": "Vault"}
    assert validate_tool_arguments("request_credential", arguments, schema=schema) is not None
    arguments["kind"] = "token"
    assert validate_tool_arguments("request_credential", arguments, schema=schema) is None


async def test_approving_a_request_for_the_account_kind_writes_nothing(env: _Env) -> None:
    service = NotificationService(
        env.factory,
        PauseWaiter(),
        SimpleNamespace(publish=AsyncMock()),
        SimpleNamespace(guardrails=SimpleNamespace(submit_decision=AsyncMock())),
    )
    notification = await service.create(
        notification_id="auth_forged",
        notification_type="credential_request",
        user_email=ALICE,
        conversation_id="conv-1",
        payload={
            "credential_id": "vault",
            "kind": "bitwarden_account",
            "label": "Vault",
            "origin_agent_id": "agent-1",
            "required_fields": [],
        },
    )
    with pytest.raises(ValueError, match="cannot be requested"):
        await resolve_credential_notification(
            service=service,
            notification=notification,
            decision="approve",
            user_email=ALICE,
            credentials_provider=env.provider,
            response_payload=dict(ACCOUNT),
        )
    assert not await env.provider.credential_exists("vault", ALICE)
    async with env.factory() as session:
        agent = await get_agent(session, "agent-1")
    assert not (agent.permissions or {}).get("allowed_credentials")


async def test_grant_helpers_refuse_the_account(env: _Env) -> None:
    await _account(env)
    async with env.factory() as session:
        with pytest.raises(CredentialGrantError):
            await grant_credential_to_agent(
                session, agent_id="agent-1", credential_id="vault", owner_email=ALICE
            )
        # Also without the owner the agent row names it.
        with pytest.raises(CredentialGrantError):
            await grant_credential_to_agent(session, agent_id="agent-1", credential_id="vault")
        await session.rollback()
        credential = (
            await session.execute(
                select(CredentialRow).where(CredentialRow.credential_id == "vault")
            )
        ).scalar_one()
        row = await get_agent(session, "agent-1")
        assert row is not None
        with pytest.raises(CredentialGrantError):
            await update_credential_assignment(
                session,
                agent_id="agent-1",
                owner_email=ALICE,
                credential=credential,
                grant=True,
                expected_updated_at=row.updated_at.isoformat(),
            )
    with pytest.raises(CredentialGrantError):
        grant_credential_to_agent_definition(_agent(), "vault", kind="bitwarden_account")
    async with env.factory() as session:
        row = await get_agent(session, "agent-1")
        assert not (row.permissions or {}).get("allowed_credentials")


async def test_every_agent_write_path_refuses_the_account(env: _Env) -> None:
    await _account(env)
    async with env.factory() as session:
        with pytest.raises(CredentialGrantError):
            await update_agent(
                session, "agent-1", updates={"permissions": {"allowed_credentials": ["vault"]}}
            )
        await session.rollback()
        with pytest.raises(CredentialGrantError):
            await create_agent(
                session,
                agent_id="agent-3",
                owner_email=ALICE,
                name="Agent 3",
                permissions={"allowed_credentials": ["keep", "vault"]},
            )
        await session.rollback()
        with pytest.raises(CredentialGrantError):
            await upsert_system_agent_override(
                session,
                owner_email=ALICE,
                agent_id="system:coder",
                permissions_override={"allowed_credentials": ["vault"]},
            )
        await session.rollback()
        # Another user's credential of the same ID is not Alice's.
        await create_agent(
            session,
            agent_id="bobs-agent-2",
            owner_email=BOB,
            name="Bob 2",
            permissions={"allowed_credentials": ["vault"]},
        )
        await session.commit()


async def _manage(env: _Env, action: str, **arguments: Any) -> dict[str, Any]:
    deps = AgentManagementDependencies(session_factory=env.factory, credentials=env.provider)
    return await handle_agent_management_action(
        deps=deps,
        actor_email=ALICE,
        current_agent_id="agent-2",
        self_mutation_approved=True,  # a person approved the change
        arguments={"action": action, "agent_id": "agent-1", **arguments},
    )


async def test_manage_agents_cannot_assign_the_account(env: _Env) -> None:
    await _account(env)
    async with env.factory() as session:
        row = await get_agent(session, "agent-1")
        assert row is not None
        stamp = row.updated_at.isoformat()

    with pytest.raises(AgentManagementError, match="cannot be assigned"):
        await _manage(
            env,
            "credentials_grant",
            credential_id="vault",
            expected_updated_at=stamp,
        )
    async with env.factory() as session:
        row = await get_agent(session, "agent-1")
        assert not (row.permissions or {}).get("allowed_credentials")


async def test_the_kind_cannot_change_into_or_out_of_the_account(env: _Env) -> None:
    await _account(env)
    await env.provider.upsert_credential(
        credential_id="plain", user_email=ALICE, kind="token", label="Plain", payload={"token": "t"}
    )

    # Even the owner, and even with no connection pointing at it.
    attempts = [
        ("vault", "token", {"token": "x"}),  # out of the account kind
        ("plain", "bitwarden_account", dict(ACCOUNT)),  # into it
    ]
    for credential_id, kind, payload in attempts:
        with pytest.raises(CredentialAccessError) as excinfo:
            await env.provider.upsert_credential(
                credential_id=credential_id,
                user_email=ALICE,
                kind=kind,
                label="Converted",
                payload=payload,
                user_managed=True,
            )
        assert excinfo.value.code == "credential_kind_change_not_allowed"

    assert await env.provider.read_owner_credential(ALICE, "vault") == ACCOUNT
    plain = await env.provider.get_credential("plain", ALICE)
    assert plain is not None and plain.kind == "token" and plain.field_names == ["token"]

    # Delete and create anew is the supported path.
    assert await env.provider.delete_credential("plain", ALICE)
    created = await _account(env, "plain")
    assert created.kind == "bitwarden_account"
