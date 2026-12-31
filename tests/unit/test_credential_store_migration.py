"""Migrations 231 and 250 and their startup bootstrap twins: the vault connections table."""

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

PREVIOUS = "230_credential_external_source"
CREATED = "231_credential_store_connections"
LATEST = "251_command_descriptions"
TABLE = "credential_store_connections"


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
        foreign_keys = [
            (item["constrained_columns"], item["referred_table"], item["referred_columns"])
            for item in inspector.get_foreign_keys(TABLE)
        ]
        return {
            "columns": {
                column["name"]: (column["nullable"], str(column["type"]).upper())
                for column in inspector.get_columns(TABLE)
            },
            "foreign_keys": sorted(foreign_keys),
            "unique": sorted(
                tuple(item["column_names"]) for item in inspector.get_unique_constraints(TABLE)
            ),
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
                "INSERT INTO credentials (row_id, credential_id, user_email, scope, kind, "
                "label, encrypted_payload, version, status, created_at, updated_at) "
                "VALUES ('credrow_vault', 'vault', 'alice@example.org', 'user', "
                "'bitwarden_account', 'Vault', :payload, 1, 'active', CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP)"
            ),
            {"payload": b"opaque"},
        )


_INSERT = sa.text(
    "INSERT INTO credential_store_connections (connection_id, user_email, name, provider, "
    "server, base_url, credential_id, created_at, updated_at) VALUES (:id, :email, :name, "
    "'bitwarden', :server, :base_url, :credential_id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
)


def _values(**overrides: Any) -> dict[str, Any]:
    return {
        "id": "csc_1",
        "email": "alice@example.org",
        "name": "Home",
        "server": "bitwarden_eu",
        "base_url": None,
        "credential_id": "vault",
        **overrides,
    }


async def _rejected(engine: AsyncEngine, **overrides: Any) -> None:
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(_INSERT, _values(**overrides))


async def _exercise_constraints(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(_INSERT, _values())
        row = (
            await connection.execute(
                sa.text("SELECT enabled, revision FROM credential_store_connections")
            )
        ).one()
    assert tuple(row) == (True, 1)  # server defaults

    await _rejected(engine, id="csc_2")  # same (user, name)
    await _rejected(engine, id="csc_3", name="Other", credential_id="missing")
    # The composite key binds the owner: Bob cannot point at Alice's credential.
    await _rejected(engine, id="csc_4", email="bob@example.org", name="Bobs")
    await _rejected(engine, id="csc_5", name="Other", server="elsewhere")
    await _rejected(engine, id="csc_6", name="Other", server="custom")  # custom needs a URL
    await _rejected(engine, id="csc_7", name="Other", base_url="https://vault.example.org")

    async with engine.begin() as connection:
        await connection.execute(
            _INSERT,
            _values(
                id="csc_8", name="Custom", server="custom", base_url="https://vault.example.org"
            ),
        )
    with pytest.raises(IntegrityError):  # ON DELETE RESTRICT
        async with engine.begin() as connection:
            await connection.execute(
                sa.text("DELETE FROM credentials WHERE credential_id = 'vault'")
            )


async def _all_read_only(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                sa.text(
                    "SELECT read_only, new_items_collection_id, writes "
                    "FROM credential_store_connections"
                )
            )
        ).all()
    assert rows
    assert {tuple(row) for row in rows} == {(True, None, 0)}


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    assert await _shape(engine) == {}
    await _insert_previous_data(engine)

    await _alembic(engine, "upgrade", CREATED)
    created = await _shape(engine)
    assert created["foreign_keys"] == [
        (["user_email"], "users", ["email"]),
        (["user_email", "credential_id"], "credentials", ["user_email", "credential_id"]),
    ]
    assert ("user_email", "name") in created["unique"]
    assert created["columns"]["base_url"][0] is True
    assert created["columns"]["credential_id"][0] is False
    await _exercise_constraints(engine)

    # Connections made before writes existed stay read-only.
    await _alembic(engine, "upgrade", LATEST)
    migrated = await _shape(engine)
    await _all_read_only(engine)
    await _alembic(engine, "downgrade", CREATED)
    assert await _shape(engine) == created

    # Downgrade refuses to drop configured connections, then drops the empty table.
    with pytest.raises(RuntimeError, match="connection"):
        await _alembic(engine, "downgrade", PREVIOUS)
    async with engine.begin() as connection:
        await connection.execute(sa.text("DELETE FROM credential_store_connections"))
    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _shape(engine) == {}

    # So does the bootstrap, for a table that exists already.
    await _alembic(engine, "upgrade", CREATED)
    async with engine.begin() as connection:
        await connection.execute(_INSERT, _values())
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == migrated
    await _all_read_only(engine)
    async with engine.begin() as connection:
        # Migration 232 owns this table; the bootstrap created it as well.
        await connection.execute(sa.text("DROP TABLE credential_store_operators"))
        await connection.execute(sa.text("DELETE FROM credential_store_connections"))
    await _alembic(engine, "downgrade", PREVIOUS)

    # Bootstrap on the previous schema creates the table, and twice changes nothing.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == migrated

    # The migration tolerates a table a startup bootstrap already created.
    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == migrated
    await _exercise_constraints_after_bootstrap(engine)


async def _exercise_constraints_after_bootstrap(engine: AsyncEngine) -> None:
    await _rejected(engine, id="csc_9", name="Home", credential_id="missing")
    async with engine.begin() as connection:
        await connection.execute(_INSERT, _values(id="csc_10"))
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(
                sa.text("DELETE FROM credentials WHERE credential_id = 'vault'")
            )


async def test_credential_store_migration_and_bootstrap_on_sqlite(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stores.db'}")
    try:
        await _exercise(engine)
    finally:
        await engine.dispose()


async def test_fresh_bootstrap_matches_the_migrated_schema(tmp_path: Path) -> None:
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


async def test_credential_store_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)
