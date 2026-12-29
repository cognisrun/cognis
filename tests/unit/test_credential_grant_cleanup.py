"""One-time removal of agent credential grants whose credential exists in no store."""

from __future__ import annotations

import importlib
import os

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.store.credential_grant_cleanup import remove_orphaned_credential_grants
from cognis.store.models import Agent, Base, CredentialRow, SystemAgentOverride, User

ALICE = "alice@example.com"
BOB = "bob@example.com"

# credential_id -> holder; "shared-id" is held only by bob, whose store serves alice's
# agent when bob runs it on his own executor.
CREDENTIALS = {("mail", ALICE), ("shared-id", BOB)}
AGENTS = {
    "alpha": (ALICE, {"allowed_credentials": ["mail", "gone", "shared-id"], "can_delegate": True}),
    "beta": (BOB, {"allowed_credentials": ["gone", "also-gone"]}),
    "gamma": (ALICE, {"allowed_credentials": ["mail"]}),
    "delta": (BOB, {"allowed_secrets": ["s"]}),
}
OVERRIDES = {
    "ovr-1": (ALICE, "system-helper", {"allowed_credentials": ["gone", "mail"]}),
    "ovr-2": (BOB, "system-helper", None),
}
EXPECTED_AGENTS = {
    "alpha": {"allowed_credentials": ["mail", "shared-id"], "can_delegate": True},
    "beta": {"allowed_credentials": []},
    "gamma": {"allowed_credentials": ["mail"]},
    "delta": {"allowed_secrets": ["s"]},
}
EXPECTED_OVERRIDES = {"ovr-1": {"allowed_credentials": ["mail"]}, "ovr-2": None}


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_orphaned_grants_are_removed_once(upgrade_path, database):
    if database == "sqlite":
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        engine = create_async_engine(url.replace("postgresql://", "postgresql+asyncpg://", 1))
    async with engine.begin() as connection:
        if database == "postgresql":
            await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        for email in (ALICE, BOB):
            db.add(User(email=email, name=email))
        await db.flush()
        for agent_id, (owner, permissions) in AGENTS.items():
            db.add(
                Agent(agent_id=agent_id, owner_email=owner, name=agent_id, permissions=permissions)
            )
        for override_id, (owner, agent_id, permissions) in OVERRIDES.items():
            db.add(
                SystemAgentOverride(
                    override_id=override_id,
                    owner_email=owner,
                    agent_id=agent_id,
                    permissions_override=permissions,
                )
            )
        for credential_id, holder in CREDENTIALS:
            db.add(
                CredentialRow(
                    row_id=f"row-{credential_id}",
                    credential_id=credential_id,
                    user_email=holder,
                    kind="token",
                    label=credential_id,
                    encrypted_payload=b"opaque",
                )
            )
        await db.commit()

    removed: list[int] = []

    def upgrade(connection):
        if upgrade_path == "bootstrap":
            removed.append(remove_orphaned_credential_grants(connection))
        else:
            migration = importlib.import_module(
                "cognis.store.migrations.versions.233_remove_orphaned_credential_grants"
            )
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()

    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
        await connection.run_sync(upgrade)
    if upgrade_path == "bootstrap":
        assert removed == [4, 0]

    async def state() -> tuple[dict, dict]:
        async with factory() as db:
            agents = dict((await db.execute(select(Agent.agent_id, Agent.permissions))).all())
            overrides = dict(
                (
                    await db.execute(
                        select(
                            SystemAgentOverride.override_id,
                            SystemAgentOverride.permissions_override,
                        )
                    )
                ).all()
            )
        return agents, overrides

    assert await state() == (EXPECTED_AGENTS, EXPECTED_OVERRIDES)

    # An owner may allow an ID before its credential is stored; a later start keeps it.
    async with factory() as db:
        await db.execute(
            update(Agent)
            .where(Agent.agent_id == "gamma")
            .values(permissions={"allowed_credentials": ["mail", "not-stored-yet"]})
        )
        await db.commit()
    async with engine.begin() as connection:
        await connection.run_sync(remove_orphaned_credential_grants)
    agents, _ = await state()
    assert agents["gamma"] == {"allowed_credentials": ["mail", "not-stored-yet"]}
    await engine.dispose()
