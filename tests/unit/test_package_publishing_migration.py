"""Both schema paths add package publishing, keep existing rows and converge."""

from __future__ import annotations

import importlib
import uuid
from datetime import UTC, datetime

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from cognis.store.package_publishing_schema import ensure_package_publishing
from cognis.store.packages_schema import ensure_package_plan_project, ensure_packages
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATION = "cognis.store.migrations.versions.218_package_publishing"
VERSION_COLUMNS = {
    "release_digest",
    "storage_ref",
    "published_by",
    "visibility",
    "visibility_targets",
    "size_bytes",
    "released_at",
    "withdrawn_at",
    "capabilities",
    "executable",
}
PLAN_COLUMNS = {"release_digest", "audience_id", "audience_version"}
TABLES = {"package_publishers", "package_release_skills", "package_audiences", "package_fences"}


def _previous_schema(conn) -> None:
    """Packages as they were at revision 217: a bundled version and a plan."""
    ensure_packages(conn)
    ensure_package_plan_project(conn)
    assert not TABLES & set(inspect(conn).get_table_names())
    for column in VERSION_COLUMNS:
        conn.execute(text(f"ALTER TABLE package_versions DROP COLUMN {column}"))
    for column in PLAN_COLUMNS:
        conn.execute(text(f"ALTER TABLE package_plans DROP COLUMN {column}"))
    conn.execute(
        text(
            "INSERT INTO package_versions (package_id, version, source, manifest, content_hash, "
            "created_at) VALUES ('cognis.journal', '1.0.0', 'bundled', '{}', 'hash', "
            "'2026-12-01 08:00:00+00:00')"
        )
    )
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
    inspector = inspect(conn)
    versions = {c["name"]: c for c in inspector.get_columns("package_versions")}
    assert versions.keys() >= VERSION_COLUMNS
    assert not versions["visibility"]["nullable"]
    assert not versions["executable"]["nullable"]
    assert {c["name"] for c in inspector.get_columns("package_plans")} >= PLAN_COLUMNS
    assert set(inspector.get_table_names()) >= TABLES
    audience_indexes = {
        index["name"]: index for index in inspector.get_indexes("package_audiences")
    }
    assert audience_indexes["ux_package_audiences_active"]["unique"]
    # Existing bundled versions are visible to everyone and not executable.
    assert list(
        conn.execute(
            text(
                "SELECT package_id, visibility, executable, release_digest, storage_ref "
                "FROM package_versions"
            )
        )
    ) == [("cognis.journal", "everyone", False, None, None)]
    assert list(
        conn.execute(text("SELECT plan_id, release_digest, audience_id FROM package_plans"))
    ) == [("pplan_old", None, None)]
    # One active audience per (package, type, ref); a removed one does not count.
    insert = (
        "INSERT INTO package_audiences (audience_id, package_id, audience_type, audience_ref, "
        "version, granted_by, granted_at, removed_at) VALUES (:id, 'local.alice.notes', 'user', "
        "'bob@example.org', '1.0.0', 'bob@example.org', '2026-12-01 08:00:00+00:00', :removed)"
    )
    conn.execute(
        text(insert), {"id": "paud_removed", "removed": datetime(2026, 12, 1, 9, tzinfo=UTC)}
    )
    conn.execute(text(insert), {"id": "paud_live", "removed": None})
    with pytest.raises(Exception, match="(?i)unique"), conn.begin_nested():
        conn.execute(text(insert), {"id": "paud_twin", "removed": None})
    conn.execute(text("DELETE FROM package_audiences"))


def _run(conn, step: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(importlib.import_module(MIGRATION), step)()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_package_publishing_migration(tmp_path, backend, upgrade_path):
    schema = f"package_publishing_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def exercise(conn):
        _previous_schema(conn)
        if upgrade_path != "alembic":
            ensure_package_publishing(conn)
            ensure_package_publishing(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _assert_current(conn)
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        inspector = inspect(conn)
        assert not TABLES & set(inspector.get_table_names())
        assert not VERSION_COLUMNS & {c["name"] for c in inspector.get_columns("package_versions")}
        assert not PLAN_COLUMNS & {c["name"] for c in inspector.get_columns("package_plans")}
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
async def test_full_schema_bootstrap_twice_has_package_publishing(tmp_path, backend):
    from cognis.bootstrap import run_schema_bootstrap

    schema = f"package_publishing_full_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    try:
        await run_schema_bootstrap(engine)
        await run_schema_bootstrap(engine)
        async with engine.begin() as conn:
            tables, columns = await conn.run_sync(
                lambda sync: (
                    set(inspect(sync).get_table_names()),
                    {c["name"] for c in inspect(sync).get_columns("package_versions")},
                )
            )
        assert tables >= TABLES
        assert columns >= VERSION_COLUMNS
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
