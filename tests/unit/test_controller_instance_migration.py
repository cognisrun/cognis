from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import inspect, text

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.database import create_engine as create_async_engine


@contextmanager
def _preserve_logging_state() -> Iterator[None]:
    import logging

    handlers = list(logging.root.handlers)
    level = logging.root.level
    try:
        yield
    finally:
        logging.root.handlers[:] = handlers
        logging.root.setLevel(level)


def _schema(path: Path) -> dict[str, Any]:
    engine = create_sync_engine(f"sqlite:///{path}")
    try:
        inspector = inspect(engine)
        return {
            "columns": {
                column["name"]: (column["nullable"], str(column["type"]))
                for column in inspector.get_columns("controller_instances")
            },
            "pk": tuple(inspector.get_pk_constraint("controller_instances")["constrained_columns"]),
            "indexes": {
                index["name"]: tuple(index["column_names"])
                for index in inspector.get_indexes("controller_instances")
            },
            "checks": {
                item["name"] for item in inspector.get_check_constraints("controller_instances")
            },
        }
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_controller_instance_bootstrap_matches_migration(tmp_path: Path) -> None:
    bootstrap_path = tmp_path / "bootstrap.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{bootstrap_path}")
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    await engine.dispose()

    migration_path = tmp_path / "migration.db"
    config = Config("cognis/store/migrations/alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{migration_path}")
    with _preserve_logging_state():
        command.upgrade(config, "225_controller_instance_role")

    assert _schema(bootstrap_path) == _schema(migration_path)
    schema = _schema(bootstrap_path)
    assert schema["pk"] == ("owner_id",)
    assert schema["indexes"] == {
        "ix_controller_instances_controller": ("controller_id",),
        "ix_controller_instances_expires": ("expires_at",),
    }
    assert schema["checks"] == {"ck_controller_instances_lifecycle_state"}

    # Later migrations cannot be downgraded; the table's own revision can.
    legacy_path = tmp_path / "legacy.db"
    config.set_main_option("sqlalchemy.url", f"sqlite:///{legacy_path}")
    with _preserve_logging_state():
        command.upgrade(config, "099_controller_instances")
        command.downgrade(config, "098_schedule_fires")
    downgraded_engine = create_sync_engine(f"sqlite:///{legacy_path}")
    try:
        assert "controller_instances" not in inspect(downgraded_engine).get_table_names()
    finally:
        downgraded_engine.dispose()


@pytest.mark.asyncio
async def test_process_role_column_keeps_existing_incarnations(tmp_path: Path) -> None:
    path = tmp_path / "roles.db"
    config = Config("cognis/store/migrations/alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    with _preserve_logging_state():
        command.upgrade(config, "224_work_item_links")
    engine = create_sync_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO controller_instances (owner_id, controller_id, incarnation_id, "
                "internal_url, lifecycle_state, heartbeat_at, expires_at, created_at, updated_at) "
                "VALUES ('cognis-0:a', 'cognis-0', 'a', 'http://cognis-0:8080', 'ready', "
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    def rows() -> list[tuple[Any, ...]]:
        with engine.connect() as connection:
            columns = {
                item["name"] for item in inspect(connection).get_columns("controller_instances")
            }
            selected = "owner_id, internal_url" + (
                ", process_role" if "process_role" in columns else ""
            )
            return [
                tuple(item)
                for item in connection.execute(text(f"SELECT {selected} FROM controller_instances"))
            ]

    try:
        with _preserve_logging_state():
            command.upgrade(config, "225_controller_instance_role")
        assert rows() == [("cognis-0:a", "http://cognis-0:8080", None)]
        with _preserve_logging_state():
            command.downgrade(config, "224_work_item_links")
        assert rows() == [("cognis-0:a", "http://cognis-0:8080")]

        # Startup bootstrap of an installation from before roles adds the same column.
        async_engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        await run_schema_bootstrap(async_engine)
        await run_schema_bootstrap(async_engine)
        await async_engine.dispose()
        assert rows() == [("cognis-0:a", "http://cognis-0:8080", None)]
    finally:
        engine.dispose()
