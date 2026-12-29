"""Migration 232 and its startup bootstrap twin add the vault connection operators table."""

from __future__ import annotations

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

PREVIOUS = "231_credential_store_connections"
LATEST = "232_credential_store_operators"
TABLE = "credential_store_operators"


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


async def _shape(engine: AsyncEngine) -> dict[str, Any]:
    def inspect(connection: sa.Connection) -> dict[str, Any]:
        inspector = sa.inspect(connection)
        if TABLE not in inspector.get_table_names():
            return {}
        return {
            "columns": {
                column["name"]: (column["nullable"], str(column["type"]).upper())
                for column in inspector.get_columns(TABLE)
            },
            "primary_key": inspector.get_pk_constraint(TABLE)["constrained_columns"],
            "foreign_keys": sorted(
                (
                    item["constrained_columns"],
                    item["referred_table"],
                    item["referred_columns"],
                    item["options"].get("ondelete"),
                )
                for item in inspector.get_foreign_keys(TABLE)
            ),
            "indexes": sorted(tuple(item["column_names"]) for item in inspector.get_indexes(TABLE)),
        }

    async with engine.connect() as connection:
        return await connection.run_sync(inspect)


async def _insert_previous_data(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        for email in ("alice@example.org", "bob@example.org"):
            await connection.execute(
                sa.text(
                    "INSERT INTO users (email, role, is_active, created_at, updated_at, "
                    "auth_version) VALUES (:email, 'user', true, CURRENT_TIMESTAMP, "
                    "CURRENT_TIMESTAMP, 0)"
                ),
                {"email": email},
            )
        await connection.execute(
            sa.text(
                "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, "
                "hidden, status, created_at, updated_at) VALUES "
                "('agent_a', 'alice@example.org', 'A', 'primary', false, false, 'active', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        await connection.execute(
            sa.text(
                "INSERT INTO credentials (row_id, credential_id, user_email, scope, kind, "
                "label, encrypted_payload, version, status, created_at, updated_at) "
                "VALUES ('credrow_vault', 'vault', 'alice@example.org', 'user', "
                "'bitwarden_account', 'Vault', :payload, 1, 'active', CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP)"
            ),
            {"payload": b"opaque"},
        )
        await connection.execute(
            sa.text(
                "INSERT INTO credential_store_connections (connection_id, user_email, name, "
                "provider, server, base_url, credential_id, created_at, updated_at) VALUES "
                "('csc_1', 'alice@example.org', 'Home', 'bitwarden', 'bitwarden_eu', NULL, "
                "'vault', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )


_INSERT = sa.text(
    "INSERT INTO credential_store_operators (connection_id, agent_id, mode, created_at, "
    "created_by) VALUES (:connection_id, :agent_id, :mode, CURRENT_TIMESTAMP, "
    "'alice@example.org')"
)


async def _operator_count(engine: AsyncEngine) -> int:
    async with engine.connect() as connection:
        return int(
            (
                await connection.execute(sa.text("SELECT COUNT(*) FROM credential_store_operators"))
            ).scalar_one()
        )


async def _rejected(engine: AsyncEngine, **values: str) -> None:
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(_INSERT, values)


async def _exercise_constraints(engine: AsyncEngine) -> None:
    ok = {"connection_id": "csc_1", "agent_id": "agent_a", "mode": "read"}
    async with engine.begin() as connection:
        await connection.execute(_INSERT, ok)
    assert await _operator_count(engine) == 1

    await _rejected(engine, **ok)  # primary key (connection, agent)
    await _rejected(engine, **{**ok, "agent_id": "missing"})
    await _rejected(engine, **{**ok, "connection_id": "missing"})
    await _rejected(engine, **{**ok, "mode": "admin"})

    # ON DELETE CASCADE from the agent, and from the connection.
    async with engine.begin() as connection:
        await connection.execute(sa.text("DELETE FROM agents WHERE agent_id = 'agent_a'"))
    assert await _operator_count(engine) == 0
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "INSERT INTO agents (agent_id, owner_email, name, agent_type, is_system, "
                "hidden, status, created_at, updated_at) VALUES "
                "('agent_a', 'alice@example.org', 'A', 'primary', false, false, 'active', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        await connection.execute(_INSERT, {**ok, "mode": "read_write"})
    async with engine.begin() as connection:
        await connection.execute(
            sa.text("DELETE FROM credential_store_connections WHERE connection_id = 'csc_1'")
        )
    assert await _operator_count(engine) == 0


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    assert await _shape(engine) == {}
    await _insert_previous_data(engine)

    await _alembic(engine, "upgrade", LATEST)
    migrated = await _shape(engine)
    assert migrated["primary_key"] == ["connection_id", "agent_id"]
    assert migrated["columns"]["mode"][0] is False
    assert migrated["columns"]["created_by"][0] is False
    assert migrated["foreign_keys"] == [
        (["agent_id"], "agents", ["agent_id"], "CASCADE"),
        (["connection_id"], "credential_store_connections", ["connection_id"], "CASCADE"),
    ]
    await _exercise_constraints(engine)

    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _shape(engine) == {}

    # Bootstrap on the previous schema creates the table, and twice changes nothing.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == migrated

    # The migration tolerates a table a startup bootstrap already created.
    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == migrated


async def test_credential_store_operators_migration_and_bootstrap_on_sqlite(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'operators.db'}")
    try:
        await _exercise(engine)
    finally:
        await engine.dispose()


async def test_fresh_bootstrap_matches_the_migrated_operators_schema(tmp_path: Path) -> None:
    migrated_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migrated.db'}")
    fresh_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        await _alembic(migrated_engine, "upgrade", LATEST)
        await run_schema_bootstrap(fresh_engine)
        await run_schema_bootstrap(fresh_engine)
        assert await _shape(fresh_engine) == await _shape(migrated_engine)
    finally:
        await migrated_engine.dispose()
        await fresh_engine.dispose()


async def test_credential_store_operators_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)
