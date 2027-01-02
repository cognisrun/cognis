from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import schema as sa_schema
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

import cognis.core.credential_grants as grants
from cognis.core.agent_management import (
    AgentManagementDependencies,
    AgentManagementError,
    handle_agent_management_action,
)
from cognis.core.skill_tool_credentials import resolve_skill_tool_credentials
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.database import create_session_factory
from cognis.store.models import AuditLog, Base, SystemAgentOverride
from cognis.store.queries import create_agent, create_user, get_agent, update_agent
from cognis.tools.builtin.agent_management import (
    MANAGE_AGENTS_TOOL,
    handle_agent_management_tool,
)

OWNER = "owner@example.com"
FOREIGN = "foreign@example.com"
CANARY = "secret-value-must-never-reach-tool-output"


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def deps(request: Any, tmp_path: Any) -> Any:
    admin = None
    schema_name = f"credential_grants_{uuid.uuid4().hex}"
    if request.param == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(sa_schema.CreateSchema(schema_name))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": f'"{schema_name}"'}}
        )
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/grants.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    key_path = tmp_path / "test-key"
    key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
    provider = EncryptedDBCredentialsProvider(factory, str(key_path))
    result = AgentManagementDependencies(session_factory=factory, credentials=provider)
    async with factory() as session:
        for email in (OWNER, FOREIGN):
            await create_user(session, email=email, name=email, password_hash="hash", role="admin")
        for agent_id, owner in (("manager", OWNER), ("target", OWNER), ("foreign", FOREIGN)):
            await create_agent(
                session,
                agent_id=agent_id,
                owner_email=owner,
                name=agent_id,
                status="draft",
                permissions={"allowed_knowledgebases": ["egypt"], "allowed_credentials": ["keep"]},
            )
        await session.commit()
    for credential_id, owner in (("account", OWNER), ("foreign-account", FOREIGN)):
        await provider.upsert_credential(
            credential_id=credential_id,
            user_email=owner,
            kind="username_password",
            label=CANARY,
            description=CANARY,
            payload={"password": CANARY},
            metadata={"untrusted": CANARY},
        )
    try:
        yield result
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema_name, cascade=True))
            await admin.dispose()


async def action(
    deps: Any, operation: str, *, approved: bool = True, **kwargs: Any
) -> dict[str, Any]:
    """One manage_agents call; a person approved it unless ``approved=False``
    (an agent's change to an agent needs that)."""
    return await handle_agent_management_action(
        deps=deps,
        actor_email=OWNER,
        current_agent_id="manager",
        arguments={
            "action": operation,
            "agent_id": "target",
            "credential_id": "account",
            **kwargs,
        },
        self_mutation_approved=approved,
    )


@pytest.mark.asyncio
async def test_roundtrip_preserves_permissions_and_never_exposes_secrets(
    deps: Any, monkeypatch: Any, caplog: Any
) -> None:
    provider = deps.credentials
    resolve = provider.resolve_ref
    monkeypatch.setattr(
        provider, "resolve_ref", AsyncMock(side_effect=AssertionError("resolution"))
    )
    read = await action(deps, "credentials_get")
    assert read["assigned"] is False
    outputs = [read]
    for operation, changed in (
        ("credentials_grant", True),
        ("credentials_grant", False),
        ("credentials_revoke", True),
        ("credentials_revoke", False),
    ):
        result = await action(deps, operation, expected_updated_at=outputs[-1]["updated_at"])
        assert result["changed"] is changed
        outputs.append(result)
    assert CANARY not in json.dumps(outputs)
    async with deps.session_factory() as session:
        row = await get_agent(session, "target")
        assert row.permissions == {
            "allowed_knowledgebases": ["egypt"],
            "allowed_credentials": ["keep"],
        }
        assert row.status == "draft"
        audits = (await session.execute(select(AuditLog))).scalars().all()
        assert len(audits) == 4
        assert CANARY not in json.dumps([audit.details for audit in audits])
        agent = AgentDefinition(
            agent_id=row.agent_id,
            owner_email=row.owner_email,
            name=row.name,
            permissions=AgentPermissions.model_validate(row.permissions),
        )
    assert CANARY not in caplog.text
    with pytest.raises(CredentialAccessError, match="not allowed"):
        await resolve("$credential:account.password", agent=agent, user_email=OWNER)
    assert (await provider.get_credential("account", OWNER)).status == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["credentials_get", "credentials_grant", "credentials_revoke"]
)
@pytest.mark.parametrize(
    "override",
    [{"agent_id": "foreign"}, {"credential_id": "foreign-account"}, {"credential_id": "missing"}],
)
async def test_owner_only_even_for_admin(deps: Any, operation: str, override: Any) -> None:
    revision = (await action(deps, "credentials_get"))["updated_at"]
    with pytest.raises(AgentManagementError):
        await action(deps, operation, expected_updated_at=revision, **override)
    assert (await action(deps, "credentials_get"))["assigned"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"agent_id": "manager", "scope": "agent"},
        {"scope": "agent"},
        {"scope": "unknown"},
        {"status": "revoked"},
        {"expires_at": datetime(2000, 1, 1, tzinfo=UTC)},
    ],
)
async def test_grant_rejects_invalid_scope_or_inactive_credential(deps: Any, changes: Any) -> None:
    await deps.credentials.upsert_credential(
        credential_id="account",
        user_email=OWNER,
        kind="token",
        label="Account",
        payload={"token": CANARY},
        **changes,
    )
    revision = (await action(deps, "credentials_get"))["updated_at"]
    with pytest.raises(AgentManagementError):
        await action(deps, "credentials_grant", expected_updated_at=revision)
    assert (await action(deps, "credentials_get"))["assigned"] is False


@pytest.mark.asyncio
async def test_revoke_can_remove_inactive_scoped_credential(deps: Any) -> None:
    read = await action(deps, "credentials_get")
    grant = await action(deps, "credentials_grant", expected_updated_at=read["updated_at"])
    await deps.credentials.revoke_credential("account", OWNER)
    result = await action(deps, "credentials_revoke", expected_updated_at=grant["updated_at"])
    assert result["assigned"] is False
    assert result["credential"]["status"] == "revoked"


@pytest.mark.asyncio
async def test_revision_conflict_preserves_other_updates(deps: Any) -> None:
    revision = (await action(deps, "credentials_get"))["updated_at"]
    async with deps.session_factory() as session:
        await update_agent(
            session, "target", updates={"permissions": {"allowed_knowledgebases": ["new-kb"]}}
        )
        await session.commit()
    with pytest.raises(AgentManagementError, match="conflict"):
        await action(deps, "credentials_grant", expected_updated_at=revision)
    async with deps.session_factory() as session:
        assert (await get_agent(session, "target")).permissions == {
            "allowed_knowledgebases": ["new-kb"]
        }


@pytest.mark.asyncio
async def test_concurrent_grants_have_one_cas_winner(deps: Any, monkeypatch: Any) -> None:
    revision = (await action(deps, "credentials_get"))["updated_at"]
    original = grants.update_agent_if_updated_at
    both_ready = asyncio.Event()
    arrived = 0

    async def synchronized(*args: Any, **kwargs: Any) -> bool:
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            both_ready.set()
        await asyncio.wait_for(both_ready.wait(), 5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(grants, "update_agent_if_updated_at", synchronized)
    results = await asyncio.gather(
        action(deps, "credentials_grant", expected_updated_at=revision),
        action(deps, "credentials_grant", expected_updated_at=revision),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    errors = [result for result in results if isinstance(result, Exception)]
    assert len(errors) == 1
    assert isinstance(errors[0], AgentManagementError)
    assert "conflict" in str(errors[0])


@pytest.mark.asyncio
async def test_self_mutation_requires_explicit_approval(deps: Any) -> None:
    with pytest.raises(AgentManagementError, match="Self mutation"):
        await action(deps, "credentials_grant", approved=False, agent_id="manager")


@pytest.mark.asyncio
async def test_granting_another_agent_a_credential_requires_explicit_approval(deps: Any) -> None:
    with pytest.raises(AgentManagementError, match="change to an agent requires explicit"):
        await action(deps, "credentials_grant", approved=False)


@pytest.mark.asyncio
async def test_management_context_is_required(deps: Any) -> None:
    result = await handle_agent_management_tool(
        tool_name="manage_agents",
        arguments={"action": "credentials_get", "agent_id": "target", "credential_id": "account"},
        deps=deps,
        user_email=OWNER,
        current_agent_id="manager",
        runtime_access=RuntimeAccessContext(
            user_email=OWNER,
            agent_id="manager",
            agent_owner_email=OWNER,
            agent_type="primary",
            parent_session_id="parent-session",
        ),
    )
    assert result.is_error


@pytest.mark.asyncio
async def test_user_credential_requested_by_another_agent_can_be_granted_and_used(
    deps: Any,
) -> None:
    await deps.credentials.upsert_credential(
        credential_id="account",
        user_email=OWNER,
        agent_id="manager",
        scope="user",
        kind="token",
        label="Account",
        payload={"token": CANARY},
    )

    async def call(operation: str, **fields: Any) -> Any:
        result = await handle_agent_management_tool(
            tool_name="manage_agents",
            arguments={
                "action": operation,
                "agent_id": "target",
                "credential_id": "account",
                **fields,
            },
            deps=deps,
            user_email=OWNER,
            current_agent_id="manager",
            runtime_access=RuntimeAccessContext(
                user_email=OWNER,
                agent_id="manager",
                agent_owner_email=OWNER,
            ),
            # A person approved the changes.
            self_mutation_approved=True,
        )
        assert not result.is_error, result.output
        assert CANARY not in result.output
        return json.loads(result.output)

    read = await call("credentials_get")
    assert read["credential"]["agent_id"] == "manager"
    await call("credentials_grant", expected_updated_at=read["updated_at"])
    async with deps.session_factory() as session:
        row = await get_agent(session, "target")
        target = AgentDefinition(
            agent_id="target",
            owner_email=OWNER,
            name="Target",
            permissions=AgentPermissions.model_validate(row.permissions),
        )
    resolved = await deps.credentials.resolve_ref(
        "$credential:account.token",
        agent=target,
        user_email=OWNER,
    )
    assert resolved.value == CANARY
    await deps.credentials.upsert_credential(
        credential_id="account",
        user_email=OWNER,
        agent_id="manager",
        scope="agent",
        kind="token",
        label="Account",
        payload={"token": CANARY},
    )
    with pytest.raises(CredentialAccessError, match="not scoped"):
        await deps.credentials.resolve_ref(
            "$credential:account.token", agent=target, user_email=OWNER
        )


def test_strict_operation_contracts() -> None:
    def valid(arguments: dict[str, Any]) -> bool:
        return (
            validate_tool_arguments(
                "manage_agents", arguments, schema=MANAGE_AGENTS_TOOL.parameters
            )
            is None
        )

    for operation in ("credentials_get", "credentials_grant", "credentials_revoke"):
        arguments: dict[str, Any] = {
            "action": operation,
            "agent_id": "target",
            "credential_id": "account",
        }
        if operation != "credentials_get":
            arguments["expected_updated_at"] = datetime.now(UTC).isoformat()
        assert valid(arguments)
        assert not valid({**arguments, "payload": CANARY})
        assert not valid({**arguments, "credential_id": None})
        if operation != "credentials_get":
            del arguments["expected_updated_at"]
            assert not valid(arguments)


ALICE = "alice@example.com"
BOB = "bob@example.com"


async def _shared_agent(deps: Any) -> AgentDefinition:
    """An active agent of alice whose allowlist names only `team-token`; both store values."""
    async with deps.session_factory() as session:
        for email in (ALICE, BOB):
            await create_user(session, email=email, name=email, password_hash="hash", role="user")
        await create_agent(
            session,
            agent_id="shared",
            owner_email=ALICE,
            name="shared",
            status="active",
            permissions={"allowed_credentials": ["team-token"]},
        )
        await session.commit()
    for user in (ALICE, BOB):
        for credential_id in ("team-token", "extra"):
            await deps.credentials.upsert_credential(
                credential_id=credential_id,
                user_email=user,
                kind="token",
                label=credential_id,
                payload={"token": f"{credential_id}-of-{user}"},
            )
    return AgentDefinition(
        agent_id="shared",
        owner_email=ALICE,
        name="shared",
        permissions=AgentPermissions(allowed_credentials=["team-token"]),
    )


async def _bobs_credential_owner(deps: Any, *, grant: str, executor_scope: str) -> str | None:
    """Give bob a real direct or project grant and resolve his turn's credential owner."""
    from cognis.api.runtime_support import _resolve_executor_scope
    from cognis.store.project_queries import upsert_project_agent
    from cognis.store.queries import (
        create_agent_grant,
        create_conversation,
        create_project,
        create_project_grant,
    )

    project_id = None
    async with deps.session_factory() as session:
        if grant == "direct":
            await create_agent_grant(
                session,
                agent_id="shared",
                grantee_user_email=BOB,
                executor_scope=executor_scope,
                granted_by=ALICE,
            )
        else:
            project_id = "proj_shared"
            await create_project(session, owner_email=ALICE, name="Shared", project_id=project_id)
            await create_project_grant(
                session,
                project_id=project_id,
                granted_by=ALICE,
                grantee_user_email=BOB,
                permission="member",
            )
            await upsert_project_agent(
                session,
                project_id=project_id,
                agent_id="shared",
                added_by=ALICE,
                executor_scope=executor_scope,
                shared_with_members=True,
            )
        await create_conversation(
            session, BOB, "shared", "web", conversation_id="conv_bob", project_id=project_id
        )
        await session.commit()
        row = await get_agent(session, "shared")
    assert row is not None
    agent = AgentDefinition(
        agent_id=row.agent_id,
        owner_email=row.owner_email,
        name=row.name,
        permissions=row.permissions,
        execution=row.execution,
    )
    async with deps.session_factory() as session:
        _, executor_owner, *_ = await _resolve_executor_scope(
            session, agent, BOB, conversation_id="conv_bob", task_id=None
        )
    return grants.turn_credential_owner_email(
        {"executor_owner_email": executor_owner},
        acting_user_email=BOB,
        agent_owner_email=ALICE,
    )


async def _skill_environment(deps: Any, owner: str | None, credential_id: str) -> Any:
    return await resolve_skill_tool_credentials(
        session_factory=deps.session_factory,
        credentials=deps.credentials,
        credential_owner_email=owner,
        agent_id="shared",
        declarations=[{"env": "TOKEN", "id": credential_id, "field": "token"}],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["direct", "project"])
@pytest.mark.parametrize(
    ("executor_scope", "expected"),
    [("owner_executor", f"team-token-of-{ALICE}"), ("grantee_executor", f"team-token-of-{BOB}")],
)
async def test_bobs_credentials_come_from_whoever_provides_the_executor(
    deps: Any, grant: str, executor_scope: str, expected: str
) -> None:
    agent = await _shared_agent(deps)
    owner = await _bobs_credential_owner(deps, grant=grant, executor_scope=executor_scope)
    assert owner is not None

    environment = await _skill_environment(deps, owner, "team-token")
    reference = await deps.credentials.resolve_ref(
        "$credential:team-token.token", agent=agent, user_email=owner
    )

    assert environment == {"TOKEN": expected}
    assert reference.value == expected
    with pytest.raises(CredentialAccessError) as refused:
        await _skill_environment(deps, owner, "extra")
    assert refused.value.code == "credential_unavailable"
    assert "extra-of-" not in str(refused.value)


@pytest.mark.asyncio
async def test_shared_agent_without_resolved_executor_owner_has_no_credentials(
    deps: Any,
) -> None:
    await _shared_agent(deps)

    owner = grants.turn_credential_owner_email({}, acting_user_email=BOB, agent_owner_email=ALICE)

    assert owner is None
    assert (
        grants.turn_credential_owner_email({}, acting_user_email=ALICE, agent_owner_email=ALICE)
        == ALICE
    )
    with pytest.raises(CredentialAccessError) as refused:
        await _skill_environment(deps, owner, "team-token")
    assert refused.value.code == "credential_unavailable"
    assert "team-token-of-" not in str(refused.value)


@pytest.mark.asyncio
async def test_ephemeral_flag_never_opens_the_owners_store_to_unlisted_ids(deps: Any) -> None:
    agent = await _shared_agent(deps)

    async def refusal() -> tuple[str, str]:
        with pytest.raises(CredentialAccessError) as refused:
            await deps.credentials.resolve_ref(
                "$credential:challenge_planted.value", agent=agent, user_email=ALICE
            )
        return refused.value.code, refused.value.message

    without_row = await refusal()
    # Alice's own answer to one of her challenges: ephemeral, never allowlisted.
    await _store_challenge_answer(deps, notification_id="planted", user=ALICE)
    with_row = await refusal()

    assert with_row == without_row
    assert with_row[0] == "credential_not_allowed"
    with pytest.raises(CredentialAccessError) as refused:
        await _skill_environment(deps, ALICE, "challenge_planted")
    assert "answer-of-" not in str(refused.value)


async def _store_challenge_answer(deps: Any, *, notification_id: str, user: str) -> None:
    await deps.credentials.store_prepared_credential(
        deps.credentials.prepare_auth_challenge_response_write(
            notification_id=notification_id,
            user_email=user,
            value=f"answer-of-{notification_id}",
            idempotency_key=notification_id,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("credential_id", "metadata"),
    [
        ("challenge_auth_1", {}),
        ("lookalike", {"ephemeral": True}),
        ("lookalike", {"notification_id": "auth_1"}),
    ],
)
async def test_ordinary_writes_cannot_touch_the_auth_challenge_namespace(
    deps: Any, credential_id: str, metadata: dict[str, Any]
) -> None:
    await _shared_agent(deps)
    await _store_challenge_answer(deps, notification_id="auth_1", user=BOB)

    with pytest.raises(ValueError, match="reserved"):
        await deps.credentials.upsert_credential(
            credential_id=credential_id,
            user_email=BOB,
            kind="text",
            label="replacement",
            payload={"value": "replacement-value"},
            metadata=metadata,
        )

    answer = await deps.credentials.resolve_auth_challenge_response("auth_1", user_email=BOB)
    assert answer.value == "answer-of-auth_1"
    assert await deps.credentials.get_credential("lookalike", BOB) is None


@pytest.mark.asyncio
async def test_auth_challenge_answer_resolves_only_from_the_responders_challenge_row(
    deps: Any,
) -> None:
    await _shared_agent(deps)
    await _store_challenge_answer(deps, notification_id="auth_1", user=BOB)

    answer = await deps.credentials.resolve_auth_challenge_response("auth_1", user_email=BOB)

    assert answer.value == "answer-of-auth_1"
    for notification_id, user in (("auth_1", ALICE), ("auth_2", BOB)):
        with pytest.raises(CredentialAccessError) as refused:
            await deps.credentials.resolve_auth_challenge_response(notification_id, user_email=user)
        assert refused.value.code == "auth_challenge_missing_response"


@pytest.mark.asyncio
@pytest.mark.parametrize("acting_user", [ALICE, BOB])
async def test_request_credential_reports_an_other_agent_scope_as_unusable(
    deps: Any, acting_user: str
) -> None:
    agent = await _shared_agent(deps)
    await deps.credentials.upsert_credential(
        credential_id="team-token",
        user_email=acting_user,
        kind="token",
        label="team-token",
        payload={"token": "scoped-elsewhere"},
        scope="agent",
        agent_id="other-agent",
    )

    fields = await grants.settle_requested_credential_access(
        deps.session_factory,
        deps.credentials,
        agent=agent,
        credential_id="team-token",
        acting_user_email=acting_user,
        kind="token",
        persisted_by_resolution=False,
    )

    assert fields["credential_usable_by_agent"] is False
    assert fields["credential_unusable_reason"] == "credential_not_allowed"
    assert fields["agent_permissions_updated"] is False
    with pytest.raises(CredentialAccessError) as refused:
        await deps.credentials.resolve_ref(
            "$credential:team-token.token", agent=agent, user_email=acting_user
        )
    assert refused.value.code == "credential_not_allowed"


@pytest.mark.asyncio
async def test_deleting_a_credential_drops_it_from_the_owners_agents_only(deps: Any) -> None:
    await _shared_agent(deps)  # alice's "shared" allows team-token; alice and bob hold it
    async with deps.session_factory() as session:
        await create_agent(
            session,
            agent_id="bobs",
            owner_email=BOB,
            name="bobs",
            status="active",
            permissions={"allowed_credentials": ["team-token", "extra"]},
        )
        await update_agent(
            session,
            "shared",
            updates={"permissions": {"allowed_credentials": ["team-token", "extra"]}},
        )
        # Alice's overlay of a shipped system agent carries its own allowlist.
        session.add(
            SystemAgentOverride(
                override_id="ovr-alice",
                owner_email=ALICE,
                agent_id="system-helper",
                permissions_override={"allowed_credentials": ["team-token", "extra"]},
            )
        )
        await session.commit()

    assert await deps.credentials.delete_credential("team-token", ALICE) is True

    async def allowed(agent_id: str) -> list[str]:
        async with deps.session_factory() as session:
            row = await get_agent(session, agent_id)
            assert row is not None
            return list((row.permissions or {}).get("allowed_credentials") or [])

    assert await allowed("shared") == ["extra"]
    async with deps.session_factory() as session:
        override = await session.get(SystemAgentOverride, "ovr-alice")
        assert override is not None
        assert override.permissions_override == {"allowed_credentials": ["extra"]}
    # Bob's agent names Bob's own team-token, which still exists.
    assert await allowed("bobs") == ["team-token", "extra"]
    # A new credential under the old ID is not silently usable by alice's agent.
    await deps.credentials.upsert_credential(
        credential_id="team-token",
        user_email=ALICE,
        kind="token",
        label="new",
        payload={"token": "n"},
    )
    assert "team-token" not in await allowed("shared")


@pytest.mark.asyncio
async def test_a_grant_that_arrives_after_the_delete_is_not_written(deps: Any) -> None:
    # The REST route and request_credential store first and grant in a second transaction;
    # a deletion that commits in between must not be undone by the late grant.
    await _shared_agent(deps)
    async with deps.session_factory() as session:
        await update_agent(session, "shared", updates={"permissions": {"allowed_credentials": []}})
        await session.commit()
    assert await deps.credentials.delete_credential("team-token", ALICE) is True

    async with deps.session_factory() as session:
        granted = await grants.grant_credential_to_agent(
            session, agent_id="shared", credential_id="team-token", owner_email=ALICE
        )
        await session.commit()
        row = await get_agent(session, "shared")

    assert granted is False
    assert row is not None and row.permissions["allowed_credentials"] == []


@pytest.mark.asyncio
async def test_a_delete_that_removes_nothing_keeps_the_grants(deps: Any) -> None:
    await _shared_agent(deps)
    # Allowed before its credential is stored: deleting a credential alice does not have
    # must not take the grant away.
    async with deps.session_factory() as session:
        await update_agent(
            session,
            "shared",
            updates={"permissions": {"allowed_credentials": ["team-token", "not-stored-yet"]}},
        )
        await session.commit()

    assert await deps.credentials.delete_credential("not-stored-yet", ALICE) is False
    async with deps.session_factory() as session:
        row = await get_agent(session, "shared")
        assert row is not None
        assert row.permissions["allowed_credentials"] == ["team-token", "not-stored-yet"]


@pytest.mark.asyncio
async def test_a_vault_account_under_an_allowed_id_is_reported_unusable(deps: Any) -> None:
    agent = await _shared_agent(deps)  # its owner allowed "team-token"
    # Bob replaces his token under that ID with a vault account.
    await deps.credentials.delete_credential("team-token", BOB)
    await deps.credentials.upsert_credential(
        credential_id="team-token",
        user_email=BOB,
        kind="bitwarden_account",
        label="Vault account",
        payload={
            "email": "bob@example.com",
            "client_id": "user.synthetic",
            "client_secret": "synthetic-secret",
            "master_password": "synthetic-password",
        },
        user_managed=True,
    )

    fields = await grants.settle_requested_credential_access(
        deps.session_factory,
        deps.credentials,
        agent=agent,
        credential_id="team-token",
        acting_user_email=BOB,
        kind="token",  # what the request asked for; the stored row is the vault account
        persisted_by_resolution=False,
    )

    assert fields["credential_usable_by_agent"] is False
    assert fields["credential_unusable_reason"] == "credential_not_allowed"


@pytest.mark.asyncio
async def test_grantee_request_credential_never_widens_the_owners_allowlist(deps: Any) -> None:
    agent = await _shared_agent(deps)

    fields = await grants.settle_requested_credential_access(
        deps.session_factory,
        deps.credentials,
        agent=agent,
        credential_id="extra",
        acting_user_email=BOB,
        kind="token",
        persisted_by_resolution=False,
    )

    assert fields == {
        "credential_usable_by_agent": False,
        "credential_agent_access": "not_allowed",
        "credential_unusable_reason": "not_allowed_by_agent_owner",
        "agent_permissions_updated": False,
    }
    assert agent.permissions is not None
    assert agent.permissions.allowed_credentials == ["team-token"]
    async with deps.session_factory() as session:
        row = await get_agent(session, "shared")
    assert row.permissions["allowed_credentials"] == ["team-token"]


@pytest.mark.asyncio
async def test_owner_request_credential_still_persists_the_grant(deps: Any) -> None:
    agent = await _shared_agent(deps)

    fields = await grants.settle_requested_credential_access(
        deps.session_factory,
        deps.credentials,
        agent=agent,
        credential_id="extra",
        acting_user_email=ALICE,
        kind="token",
        persisted_by_resolution=False,
    )

    assert fields == {
        "credential_usable_by_agent": True,
        "credential_agent_access": "granted",
        "agent_permissions_updated": True,
    }
    async with deps.session_factory() as session:
        row = await get_agent(session, "shared")
    assert row.permissions["allowed_credentials"] == ["team-token", "extra"]
    resolved = await deps.credentials.resolve_ref(
        "$credential:extra.token", agent=agent, user_email=ALICE
    )
    assert resolved.value == f"extra-of-{ALICE}"
