"""Both schema paths add the app's status line (migration 223), keep existing setups and
converge."""

from __future__ import annotations

import importlib
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from cognis.store.packages_schema import ensure_package_status_line, ensure_packages
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATION = "cognis.store.migrations.versions.223_package_status_line"


def _run(conn, step: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(importlib.import_module(MIGRATION), step)()


def _columns(conn) -> set[str]:
    return {item["name"] for item in inspect(conn).get_columns("package_configurations")}


def _before(conn) -> None:
    """A setup as it was at revision 222: no status line."""
    ensure_packages(conn)
    conn.execute(text("ALTER TABLE package_configurations DROP COLUMN status_line"))
    conn.execute(
        text(
            "INSERT INTO package_configurations (configuration_id, package_id, package_version, "
            "owner_email, title, config, status, ledger_version, created_at, updated_at) "
            "VALUES ('pcfg_old', 'local.alice.notes', '1.0.0', 'alice@example.org', 'Notes', "
            "'{}', 'active', 0, '2026-12-01 08:00:00+00:00', '2026-12-01 08:00:00+00:00')"
        )
    )


def _current(conn) -> None:
    assert "status_line" in _columns(conn)
    rows = list(
        conn.execute(text("SELECT configuration_id, status_line FROM package_configurations"))
    )
    assert rows == [("pcfg_old", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_package_status_line_migration(tmp_path, backend, upgrade_path):
    schema = f"status_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def exercise(conn):
        _before(conn)
        if upgrade_path != "alembic":
            ensure_package_status_line(conn)
            ensure_package_status_line(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _current(conn)
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        assert "status_line" not in _columns(conn)
        _run(conn, "upgrade")
        _current(conn)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(exercise)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
