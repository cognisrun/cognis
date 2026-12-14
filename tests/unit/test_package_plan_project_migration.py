"""Both schema paths add the plan's project, keep existing plans and converge."""

from __future__ import annotations

import importlib
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from cognis.store.packages_schema import ensure_package_plan_project, ensure_packages
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATION = "cognis.store.migrations.versions.217_package_plan_project"


def _previous_schema(conn) -> None:
    """A package plan as it was at revision 216: no project."""
    ensure_packages(conn)
    conn.execute(text("ALTER TABLE package_plans DROP COLUMN project_id"))
    conn.execute(
        text(
            "INSERT INTO package_plans (plan_id, owner_email, package_id, package_version, "
            "action, config, operations, warnings, plan_hash, status, created_at, expires_at) "
            "VALUES ('pplan_old', 'alice@example.org', 'cognis.journal', '1.0.0', 'configure', "
            "'{}', '[]', '[]', 'hash', 'pending', '2026-12-01 08:00:00+00:00', "
            "'2026-12-02 08:00:00+00:00')"
        )
    )


def _assert_current(conn) -> None:
    columns = {column["name"]: column for column in inspect(conn).get_columns("package_plans")}
    assert columns["project_id"]["nullable"]
    assert list(conn.execute(text("SELECT plan_id, project_id FROM package_plans"))) == [
        ("pplan_old", None)
    ]


def _run(conn, step: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(importlib.import_module(MIGRATION), step)()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_package_plan_project_migration(tmp_path, backend, upgrade_path):
    schema = f"plan_project_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def exercise(conn):
        _previous_schema(conn)
        if upgrade_path != "alembic":
            ensure_package_plan_project(conn)
            ensure_package_plan_project(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _assert_current(conn)
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        assert "project_id" not in {c["name"] for c in inspect(conn).get_columns("package_plans")}
        _run(conn, "upgrade")
        _assert_current(conn)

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
async def test_full_schema_bootstrap_twice_has_the_plan_project(tmp_path, backend):
    from cognis.bootstrap import run_schema_bootstrap

    schema = f"plan_project_full_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    try:
        await run_schema_bootstrap(engine)
        await run_schema_bootstrap(engine)
        async with engine.begin() as conn:
            columns = await conn.run_sync(
                lambda sync: {c["name"] for c in inspect(sync).get_columns("package_plans")}
            )
        assert "project_id" in columns
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
