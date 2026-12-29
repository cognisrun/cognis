"""Migration 230 and its startup bootstrap twin add the credential source columns."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.database import create_engine as create_async_engine

PREVIOUS = "229_dock_open_items"
LATEST = "230_credential_external_source"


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


async def _columns(engine: AsyncEngine) -> dict[str, tuple[bool, str]]:
    def inspect(connection: sa.Connection) -> dict[str, tuple[bool, str]]:
        return {
            column["name"]: (column["nullable"], str(column["type"]).upper())
            for column in sa.inspect(connection).get_columns("credentials")
        }

    async with engine.connect() as connection:
        return await connection.run_sync(inspect)


async def _insert_legacy_credential(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "INSERT INTO users (email, role, is_active, created_at, updated_at, auth_version) "
                "VALUES ('alice@example.org', 'user', true, CURRENT_TIMESTAMP, "
                "CURRENT_TIMESTAMP, 0)"
            )
        )
        await connection.execute(
            sa.text(
                "INSERT INTO credentials (row_id, credential_id, user_email, scope, kind, "
                "label, encrypted_payload, version, status, created_at, updated_at) "
                "VALUES ('credrow_legacy', 'legacy', 'alice@example.org', 'user', 'token', "
                "'Legacy', :payload, 3, 'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"payload": b"opaque"},
        )


async def _legacy_rows(engine: AsyncEngine) -> list[tuple[str, str, int, bytes]]:
    async with engine.connect() as connection:
        result = await connection.execute(
            sa.text("SELECT credential_id, source, version, encrypted_payload FROM credentials")
        )
        return [tuple(row) for row in result]  # type: ignore[misc]


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    previous_columns = await _columns(engine)
    assert "source" not in previous_columns
    assert "external_ref" not in previous_columns
    await _insert_legacy_credential(engine)

    # Migration path.
    await _alembic(engine, "upgrade", LATEST)
    migrated = await _columns(engine)
    assert migrated["source"][0] is False
    assert migrated["external_ref"][0] is True
    assert await _legacy_rows(engine) == [("legacy", "builtin", 3, b"opaque")]

    # A new row without an explicit source is built-in (server default).
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "INSERT INTO credentials (row_id, credential_id, user_email, scope, kind, "
                "label, encrypted_payload, version, status, created_at, updated_at) "
                "VALUES ('credrow_new', 'new', 'alice@example.org', 'user', 'token', "
                "'New', :payload, 1, 'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"payload": b"opaque"},
        )
    async with engine.connect() as connection:
        sources = (
            await connection.execute(sa.text("SELECT DISTINCT source FROM credentials"))
        ).all()
    assert [tuple(row) for row in sources] == [("builtin",)]

    # Downgrade drops the columns and keeps the rows; bootstrap then restores them.
    await _alembic(engine, "downgrade", PREVIOUS)
    assert "source" not in await _columns(engine)

    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _columns(engine) == migrated
    assert sorted(row[:3] for row in await _legacy_rows(engine)) == [
        ("legacy", "builtin", 3),
        ("new", "builtin", 1),
    ]

    # The migration tolerates columns a startup bootstrap already added.
    await _alembic(engine, "upgrade", LATEST)
    assert await _columns(engine) == migrated


async def _exercise_downgrade_guard(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    await _insert_legacy_credential(engine)
    await _alembic(engine, "upgrade", LATEST)
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "UPDATE credentials SET source = 'vaultwarden', "
                'external_ref = \'{"connection_id": "home", "item_id": "item-1"}\''
            )
        )

    with pytest.raises(RuntimeError, match="linked credential"):
        await _alembic(engine, "downgrade", PREVIOUS)

    columns = await _columns(engine)
    assert "source" in columns and "external_ref" in columns
    async with engine.connect() as connection:
        rows = (
            await connection.execute(sa.text("SELECT credential_id, source FROM credentials"))
        ).all()
    assert [tuple(row) for row in rows] == [("legacy", "vaultwarden")]

    # Once the link is removed the downgrade proceeds.
    async with engine.begin() as connection:
        await connection.execute(sa.text("DELETE FROM credentials"))
    await _alembic(engine, "downgrade", PREVIOUS)
    assert "source" not in await _columns(engine)


async def test_credential_source_migration_and_bootstrap_on_sqlite(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'credentials.db'}")
    try:
        await _exercise(engine)
    finally:
        await engine.dispose()


async def test_downgrade_refuses_to_drop_links_on_sqlite(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'guard.db'}")
    try:
        await _exercise_downgrade_guard(engine)
    finally:
        await engine.dispose()


async def test_fresh_bootstrap_matches_the_migrated_schema(tmp_path: Path) -> None:
    migrated_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migrated.db'}")
    fresh_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        await _alembic(migrated_engine, "upgrade", LATEST)
        await run_schema_bootstrap(fresh_engine)
        await run_schema_bootstrap(fresh_engine)
        columns = await _columns(fresh_engine)
        migrated = await _columns(migrated_engine)
        assert columns["source"] == migrated["source"]
        assert columns["external_ref"][0] is True
    finally:
        await migrated_engine.dispose()
        await fresh_engine.dispose()


async def test_credential_source_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)


async def test_downgrade_refuses_to_drop_links_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise_downgrade_guard(postgres_migration_engine)
