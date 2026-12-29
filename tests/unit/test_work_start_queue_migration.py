"""Migration 234 and its bootstrap twin: task authorization/slot columns, usage indexes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.database import create_engine as create_async_engine

PREVIOUS = "233_remove_orphaned_credential_grants"
LATEST = "234_work_start_queue"
COLUMNS = ("work_authorization", "work_slot", "work_slot_limit")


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
        columns = {column["name"]: column for column in inspector.get_columns("tasks")}
        return {
            "columns": {name: columns[name]["nullable"] for name in COLUMNS if name in columns},
            "task_indexes": sorted(
                (str(index["name"]), tuple(index["column_names"]))
                for index in inspector.get_indexes("tasks")
                if index["name"] == "ix_tasks_work_slot"
            ),
            "usage_indexes": sorted(
                (str(index["name"]), tuple(index["column_names"]))
                for index in inspector.get_indexes("usage_attempts")
                if index["name"] in {"ix_usage_attempt_task", "ix_usage_attempt_conversation"}
            ),
        }

    async with engine.connect() as connection:
        return await connection.run_sync(inspect)


EXPECTED = {
    "columns": dict.fromkeys(COLUMNS, True),
    "task_indexes": [("ix_tasks_work_slot", ("work_slot", "status"))],
    "usage_indexes": [
        ("ix_usage_attempt_conversation", ("conversation_id",)),
        ("ix_usage_attempt_task", ("task_id",)),
    ],
}
EMPTY = {"columns": {}, "task_indexes": [], "usage_indexes": []}


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    # Earlier usage migrations build usage tables from the current models, so only
    # the task side is absent here.
    assert {**await _shape(engine), "usage_indexes": []} == EMPTY

    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == EXPECTED

    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _shape(engine) == EMPTY

    # Bootstrap on the previous schema adds them, and twice changes nothing.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == EXPECTED

    # The migration tolerates what a startup bootstrap already created.
    await _alembic(engine, "upgrade", LATEST)
    assert await _shape(engine) == EXPECTED


async def test_work_start_queue_migration_and_bootstrap_on_sqlite(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
    try:
        await _exercise(engine)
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


async def test_work_start_queue_migration_and_bootstrap_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)
