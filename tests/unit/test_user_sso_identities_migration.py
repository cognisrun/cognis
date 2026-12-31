"""Migration 255 and its bootstrap twin: the single sign-on identity table."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.database import create_engine as create_async_engine
from cognis.store.models import Base

PREVIOUS = "254_harness_api_sessions"
LATEST = "255_user_sso_identities"
TABLE = "user_sso_identities"


def _config(engine: AsyncEngine) -> Config:
    config = Config("cognis/store/migrations/alembic.ini")
    config.set_main_option(
        "sqlalchemy.url", engine.url.render_as_string(hide_password=False).replace("%", "%%")
    )
    config.config_file_name = None
    return config


async def _alembic(engine: AsyncEngine, action: str, revision: str) -> None:
    config = _config(engine)

    def run(connection: sa.Connection) -> None:
        config.attributes["connection"] = connection
        getattr(command, action)(config, revision)
        connection.commit()

    async with engine.connect() as connection:
        await connection.run_sync(run)


async def _shape(engine: AsyncEngine) -> dict[str, Any] | None:
    def inspect(connection: sa.Connection) -> dict[str, Any] | None:
        inspector = sa.inspect(connection)
        if not inspector.has_table(TABLE):
            return None
        return {
            "columns": {
                str(column["name"]): bool(column["nullable"])
                for column in inspector.get_columns(TABLE)
            },
            "primary_key": tuple(inspector.get_pk_constraint(TABLE)["constrained_columns"]),
            "indexes": sorted(
                (str(index["name"]), tuple(index["column_names"]))
                for index in inspector.get_indexes(TABLE)
                if index["name"] == "ix_user_sso_identities_user_email"
            ),
            "uniques": sorted(
                (str(item["name"]), tuple(item["column_names"]))
                for item in inspector.get_unique_constraints(TABLE)
            ),
            "foreign_keys": sorted(
                (
                    tuple(key["constrained_columns"]),
                    str(key["referred_table"]),
                    str((key.get("options") or {}).get("ondelete") or "").upper(),
                )
                for key in inspector.get_foreign_keys(TABLE)
            ),
        }

    async with engine.connect() as connection:
        return await connection.run_sync(inspect)


EXPECTED = {
    "columns": {
        "identity_id": False,
        "provider_id": False,
        "issuer": False,
        "subject": False,
        "user_email": False,
        "provider_email": True,
        "created_at": False,
        "last_login_at": True,
    },
    "primary_key": ("identity_id",),
    "indexes": [("ix_user_sso_identities_user_email", ("user_email",))],
    "uniques": [
        ("uq_user_sso_identities_issuer_subject", ("issuer", "subject")),
        ("uq_user_sso_identities_user_provider", ("user_email", "provider_id")),
    ],
    "foreign_keys": [(("user_email",), "users", "CASCADE")],
}


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    assert await _shape(engine) is None

    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == EXPECTED

    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _shape(engine) is None

    # Bootstrap on the previous schema adds the table, and twice changes nothing.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == EXPECTED

    # The migration tolerates what a startup bootstrap already created.
    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == EXPECTED


async def _assert_identity_constraints(engine: AsyncEngine) -> None:
    """One identity names one user, and one user has one identity per provider."""
    users = Base.metadata.tables["users"]
    identities = Base.metadata.tables[TABLE]
    now = datetime.now(UTC)

    def identity(
        identity_id: str, provider: str, issuer: str, subject: str, email: str
    ) -> dict[str, Any]:
        return {
            "identity_id": identity_id,
            "provider_id": provider,
            "issuer": issuer,
            "subject": subject,
            "user_email": email,
            "created_at": now,
        }

    async with engine.begin() as connection:
        for email in ("ada@example.com", "bob@example.com"):
            await connection.execute(
                sa.insert(users).values(
                    email=email, role="user", is_active=True, created_at=now, updated_at=now
                )
            )
        await connection.execute(
            sa.insert(identities).values(
                identity("id-1", "company", "https://idp.example.com", "sub-1", "ada@example.com")
            )
        )
        # The same subject at another issuer is another person.
        await connection.execute(
            sa.insert(identities).values(
                identity("id-2", "github", "https://github.com", "sub-1", "ada@example.com")
            )
        )
    rejected = (
        # The identity is linked to another user.
        identity("id-3", "company", "https://idp.example.com", "sub-1", "bob@example.com"),
        # The user is linked at this provider already.
        identity("id-4", "company", "https://idp.example.com", "sub-2", "ada@example.com"),
    )
    for values in rejected:
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(sa.insert(identities).values(values))
    async with engine.connect() as connection:
        count = await connection.scalar(sa.select(sa.func.count()).select_from(identities))
    assert count == 2


async def test_user_sso_identities_migration_and_bootstrap_on_sqlite(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sso.db'}")
    try:
        await _exercise(engine)
        await _assert_identity_constraints(engine)
    finally:
        await engine.dispose()


async def test_fresh_bootstrap_matches_the_migrated_schema(tmp_path: Path) -> None:
    migrated = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migrated.db'}")
    fresh = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        await _alembic(migrated, "upgrade", LATEST)
        await run_schema_bootstrap(fresh)
        assert await _shape(fresh) == await _shape(migrated) == EXPECTED
    finally:
        await migrated.dispose()
        await fresh.dispose()


async def test_user_sso_identities_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)
    await _assert_identity_constraints(postgres_migration_engine)
