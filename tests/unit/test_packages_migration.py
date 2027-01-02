"""Both schema paths create the package tables, keep their rows and converge."""

from __future__ import annotations

import importlib
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from cognis.store.packages_schema import (
    CHECKS_TABLE,
    PACKAGE_TABLES,
    RELEASE_SOURCE_COLUMN,
    ensure_package_checks,
    ensure_package_plan_callers,
    ensure_package_release_source,
    ensure_packages,
)
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATIONS = (
    "cognis.store.migrations.versions.214_packages",
    "cognis.store.migrations.versions.215_package_plan_callers",
)
CALLER_COLUMNS = ("creation_origin", "applied_by_agent_id")
COLUMNS = {
    "package_versions": {
        "package_id": False,
        "version": False,
        "source": False,
        "manifest": False,
        "content_hash": False,
        "created_at": False,
        # Added by migration 218; 214 creates the table from the current model.
        "release_digest": True,
        "storage_ref": True,
        "published_by": True,
        "visibility": False,
        "visibility_targets": True,
        "size_bytes": True,
        "released_at": True,
        "withdrawn_at": True,
        "capabilities": True,
        "executable": False,
        # Added by migration 221.
        "source_artifact_id": True,
        # Added by migration 245.
        "remote_source": True,
    },
    "package_configurations": {
        "configuration_id": False,
        "package_id": False,
        "package_version": False,
        "owner_email": False,
        "project_id": True,
        "title": False,
        "config": False,
        # Added by migration 219.
        "picks": True,
        "status": False,
        "status_detail": True,
        "claim_plan_id": True,
        "ledger_version": False,
        # Added by migration 216; 214 creates the table from the current model.
        "dismissed_health_token": True,
        # Added by migration 223.
        "status_line": True,
        "created_at": False,
        "updated_at": False,
    },
    "package_ledger": {
        "configuration_id": False,
        "resource_key": False,
        "kind": False,
        "resource_id": False,
        "payload_digest": True,
        "observed_revision": True,
        "detail": True,
        "applied_at": False,
    },
    "package_claims": {
        "owner_email": False,
        "package_id": False,
        "primary_identity": False,
        "configuration_id": False,
        "created_at": False,
    },
    "package_plans": {
        "plan_id": False,
        "owner_email": False,
        "package_id": False,
        "package_version": False,
        "configuration_id": True,
        "action": False,
        "config": False,
        "operations": False,
        "warnings": False,
        "plan_hash": False,
        "status": False,
        "operation_results": True,
        "created_by_agent_id": True,
        "creation_origin": True,
        "applied_by_agent_id": True,
        # Added by migration 217; 214 creates the table from the current model.
        "project_id": True,
        # Added by migration 218.
        "release_digest": True,
        "audience_id": True,
        "audience_version": True,
        # Added by migration 219.
        "config_picks": True,
        "claim_token": True,
        "claim_owner": True,
        "created_at": False,
        "claimed_at": True,
        "expires_at": False,
    },
}
PRIMARY_KEYS = {
    "package_versions": ["package_id", "version"],
    "package_configurations": ["configuration_id"],
    "package_ledger": ["configuration_id", "resource_key"],
    "package_claims": ["owner_email", "package_id", "primary_identity"],
    "package_plans": ["plan_id"],
}
INDEXES = {
    "package_versions": {},
    "package_configurations": {"ix_package_configurations_owner": ["owner_email", "package_id"]},
    "package_ledger": {},
    "package_claims": {"ix_package_claims_configuration": ["configuration_id"]},
    "package_plans": {
        "ix_package_plans_owner": ["owner_email", "created_at"],
        "ix_package_plans_status": ["status", "claimed_at"],
    },
}


def _assert_current(conn) -> None:
    inspector = inspect(conn)
    for table, expected in COLUMNS.items():
        assert {
            column["name"]: column["nullable"] for column in inspector.get_columns(table)
        } == expected, table
        assert inspector.get_pk_constraint(table)["constrained_columns"] == PRIMARY_KEYS[table]
        found = {index["name"]: index["column_names"] for index in inspector.get_indexes(table)}
        assert found == INDEXES[table], table
    for table in ("package_ledger", "package_claims"):
        (foreign_key,) = inspector.get_foreign_keys(table)
        assert foreign_key["referred_table"] == "package_configurations"
        assert foreign_key["options"].get("ondelete") == "CASCADE"


def _seed(conn) -> None:
    conn.execute(
        text(
            "INSERT INTO package_configurations (configuration_id, package_id, package_version, "
            "owner_email, title, config, status, ledger_version, created_at, updated_at) VALUES "
            "('pcfg_1', 'cognis.example', '1.0.0', 'alice@example.org', 'Example', '{}', "
            "'active', 2, '2026-12-01 08:00:00+00:00', '2026-12-01 08:00:00+00:00')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO package_ledger (configuration_id, resource_key, kind, resource_id, "
            "applied_at) VALUES ('pcfg_1', 'data', 'duckdb_artifact', 'art_1', "
            "'2026-12-01 08:00:00+00:00')"
        )
    )


def _rows(conn) -> list[tuple]:
    return [
        *conn.execute(text("SELECT configuration_id, ledger_version FROM package_configurations")),
        *conn.execute(text("SELECT resource_key, resource_id FROM package_ledger")),
    ]


def _run(conn, step: str, modules=MIGRATIONS) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        for module in modules if step == "upgrade" else reversed(modules):
            getattr(importlib.import_module(module), step)()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_plans_made_before_agents_could_apply_gain_their_columns(
    tmp_path, backend, upgrade_path
):
    """A database at 214, before plans recorded their caller, gains the columns."""
    schema = f"packages_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    callers = MIGRATIONS[1:]

    def plans(conn) -> list[tuple]:
        return list(conn.execute(text("SELECT plan_id, plan_hash, status FROM package_plans")))

    def exercise(conn):
        # The package tables as 214 first created them.
        ensure_packages(conn)
        for column in CALLER_COLUMNS:
            conn.execute(text(f"ALTER TABLE package_plans DROP COLUMN {column}"))
        conn.execute(
            text(
                "INSERT INTO package_plans (plan_id, owner_email, package_id, package_version, "
                "action, config, operations, warnings, plan_hash, status, created_at, "
                "expires_at) VALUES ('pplan_1', 'alice@example.org', 'cognis.example', '1.0.0', "
                "'configure', '{}', '[]', '[]', 'h', 'pending', '2026-12-01 08:00:00+00:00', "
                "'2026-12-02 08:00:00+00:00')"
            )
        )
        if upgrade_path == "bootstrap":
            ensure_packages(conn)
            ensure_package_plan_callers(conn)
            ensure_package_plan_callers(conn)
        else:
            _run(conn, "upgrade", callers)
            _run(conn, "upgrade", callers)
        _assert_current(conn)
        assert list(
            conn.execute(
                text("SELECT plan_id, creation_origin, applied_by_agent_id FROM package_plans")
            )
        ) == [("pplan_1", None, None)]
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade", callers)
        columns = {column["name"] for column in inspect(conn).get_columns("package_plans")}
        assert not set(CALLER_COLUMNS) & columns
        assert plans(conn) == [("pplan_1", "h", "pending")]
        _run(conn, "upgrade", callers)
        _assert_current(conn)
        assert plans(conn) == [("pplan_1", "h", "pending")]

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
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_releases_published_before_sources_were_recorded_gain_the_column(
    tmp_path, backend, upgrade_path
):
    """A database at 220 keeps its releases and gains their (empty) source column."""
    schema = f"packages_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    source = ("cognis.store.migrations.versions.221_package_release_source",)

    def releases(conn) -> list[tuple]:
        return list(
            conn.execute(text("SELECT package_id, version, content_hash FROM package_versions"))
        )

    def exercise(conn):
        ensure_packages(conn)
        ensure_package_plan_callers(conn)
        conn.execute(text(f"ALTER TABLE package_versions DROP COLUMN {RELEASE_SOURCE_COLUMN}"))
        conn.execute(
            text(
                "INSERT INTO package_versions (package_id, version, source, manifest, "
                "content_hash, created_at, visibility, executable) VALUES ('local.alice.notes', "
                "'1.0.0', 'instance', '{}', 'h', '2026-12-01 08:00:00+00:00', 'private', false)"
            )
        )
        if upgrade_path == "bootstrap":
            ensure_package_release_source(conn)
            ensure_package_release_source(conn)
        else:
            _run(conn, "upgrade", source)
            _run(conn, "upgrade", source)
        _assert_current(conn)
        assert list(
            conn.execute(text(f"SELECT version, {RELEASE_SOURCE_COLUMN} FROM package_versions"))
        ) == [("1.0.0", None)]
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade", source)
        columns = {column["name"] for column in inspect(conn).get_columns("package_versions")}
        assert RELEASE_SOURCE_COLUMN not in columns
        assert releases(conn) == [("local.alice.notes", "1.0.0", "h")]
        _run(conn, "upgrade", source)
        _assert_current(conn)
        assert releases(conn) == [("local.alice.notes", "1.0.0", "h")]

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
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_setups_made_before_checks_gain_the_check_table(tmp_path, backend, upgrade_path):
    """A database at 258 keeps its setups and gains an empty table of check results that
    goes with each setup."""
    schema = f"packages_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    checks = ("cognis.store.migrations.versions.259_package_checks",)

    def exercise(conn):
        ensure_packages(conn)
        ensure_package_plan_callers(conn)
        _seed(conn)
        rows = _rows(conn)
        for _ in range(2):
            if upgrade_path == "bootstrap":
                ensure_package_checks(conn)
            else:
                _run(conn, "upgrade", checks)
        inspector = inspect(conn)
        assert {
            column["name"]: column["nullable"] for column in inspector.get_columns(CHECKS_TABLE)
        } == {
            "configuration_id": False,
            "check_key": False,
            "status": False,
            "error_code": True,
            "ran_at": False,
            "duration_ms": False,
        }
        assert inspector.get_pk_constraint(CHECKS_TABLE)["constrained_columns"] == [
            "configuration_id",
            "check_key",
        ]
        (foreign_key,) = inspector.get_foreign_keys(CHECKS_TABLE)
        assert foreign_key["referred_table"] == "package_configurations"
        assert foreign_key["options"].get("ondelete") == "CASCADE"
        assert _rows(conn) == rows
        conn.execute(
            text(
                "INSERT INTO package_checks (configuration_id, check_key, status, ran_at, "
                "duration_ms) VALUES ('pcfg_1', 'tools', 'ok', '2026-12-01 08:00:00+00:00', 12)"
            )
        )
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade", checks)
        assert CHECKS_TABLE not in inspect(conn).get_table_names()
        assert _rows(conn) == rows
        _run(conn, "upgrade", checks)
        assert list(conn.execute(text("SELECT check_key FROM package_checks"))) == []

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
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_packages_migration(tmp_path, backend, upgrade_path):
    schema = f"packages_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def bootstrap(conn) -> None:
        ensure_packages(conn)
        ensure_package_plan_callers(conn)

    def exercise(conn):
        if upgrade_path != "alembic":
            bootstrap(conn)
            bootstrap(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _assert_current(conn)
        _seed(conn)
        rows = _rows(conn)
        bootstrap(conn)
        _run(conn, "upgrade")
        _assert_current(conn)
        assert _rows(conn) == rows
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        assert not set(PACKAGE_TABLES) & set(inspect(conn).get_table_names())
        bootstrap(conn)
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
