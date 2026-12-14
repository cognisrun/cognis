"""Both schema paths add the person's recorded picks (migration 219), keep existing rows
and converge."""

from __future__ import annotations

import importlib
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from cognis.store.packages_schema import ensure_package_picks, ensure_packages
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATION = "cognis.store.migrations.versions.219_package_picks"
PICKS = (("package_plans", "config_picks"), ("package_configurations", "picks"))


def _run(conn, step: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(importlib.import_module(MIGRATION), step)()


def _before_picks(conn) -> None:
    """A plan and a setup as they were at revision 218: no recorded picks."""
    ensure_packages(conn)
    for table, column in PICKS:
        conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
    conn.execute(
        text(
            "INSERT INTO package_plans (plan_id, owner_email, package_id, package_version, "
            "action, config, operations, warnings, plan_hash, status, created_at, expires_at) "
            "VALUES ('pplan_old', 'alice@example.org', 'local.alice.notes', '1.0.0', 'configure', "
            "'{}', '[]', '[]', 'hash', 'pending', '2026-12-01 08:00:00+00:00', "
            "'2026-12-02 08:00:00+00:00')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO package_configurations (configuration_id, package_id, package_version, "
            "owner_email, title, config, status, ledger_version, created_at, updated_at) "
            "VALUES ('pcfg_old', 'local.alice.notes', '1.0.0', 'alice@example.org', 'Notes', "
            "'{}', 'active', 0, '2026-12-01 08:00:00+00:00', '2026-12-01 08:00:00+00:00')"
        )
    )


def _picks_current(conn) -> None:
    for table, column in PICKS:
        columns = {item["name"]: item for item in inspect(conn).get_columns(table)}
        assert columns[column]["nullable"]
        assert list(conn.execute(text(f"SELECT {column} FROM {table}"))) == [(None,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_package_picks_migration(tmp_path, backend, upgrade_path):
    schema = f"picks_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def exercise(conn):
        _before_picks(conn)
        if upgrade_path != "alembic":
            ensure_package_picks(conn)
            ensure_package_picks(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _picks_current(conn)
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        for table, column in PICKS:
            assert column not in {item["name"] for item in inspect(conn).get_columns(table)}
        _run(conn, "upgrade")
        _picks_current(conn)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(exercise)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_full_schema_bootstrap_twice_has_the_recorded_picks(tmp_path, backend):
    from cognis.bootstrap import run_schema_bootstrap

    schema = f"picks_full_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    try:
        await run_schema_bootstrap(engine)
        await run_schema_bootstrap(engine)
        async with engine.begin() as conn:
            columns = {
                table: await conn.run_sync(
                    lambda sync, table=table: {c["name"] for c in inspect(sync).get_columns(table)}
                )
                for table, _ in PICKS
            }
        assert all(column in columns[table] for table, column in PICKS)
        assert "adopt_inputs" not in columns["package_plans"]
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
