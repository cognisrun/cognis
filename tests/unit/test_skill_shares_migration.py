"""Both schema paths add skill shares, package skills and dismissed app health, and converge."""

from __future__ import annotations

import importlib
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from cognis.store.packages_schema import ensure_packages
from cognis.store.skill_shares_schema import ensure_skill_shares_and_store
from tests.unit.test_schedule_triggers_migration import _engines

MIGRATION = "cognis.store.migrations.versions.216_skill_shares_and_store"
SHARE_COLUMNS = {
    "share_id": False,
    "skill_id": False,
    "audience_type": False,
    "audience_id": True,
    "granted_by": False,
    "granted_at": False,
    "revoked_at": True,
}


def _previous_schema(conn) -> None:
    """Users, skills and package configurations as they were at revision 215."""
    conn.execute(text("CREATE TABLE users (email VARCHAR PRIMARY KEY)"))
    conn.execute(
        text(
            "CREATE TABLE skills (skill_id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL, "
            "owner_email VARCHAR REFERENCES users(email))"
        )
    )
    ensure_packages(conn)
    conn.execute(text("ALTER TABLE package_configurations DROP COLUMN dismissed_health_token"))
    conn.execute(text("INSERT INTO users (email) VALUES ('alice@example.org')"))
    conn.execute(
        text(
            "INSERT INTO skills (skill_id, name, owner_email) "
            "VALUES ('skill_a', 'Alpha', 'alice@example.org')"
        )
    )


def _assert_current(conn) -> None:
    inspector = inspect(conn)
    assert {
        column["name"]: column["nullable"] for column in inspector.get_columns("skill_shares")
    } == SHARE_COLUMNS
    assert inspector.get_pk_constraint("skill_shares")["constrained_columns"] == ["share_id"]
    foreign_keys = {
        tuple(fk["constrained_columns"]): fk for fk in inspector.get_foreign_keys("skill_shares")
    }
    assert foreign_keys[("skill_id",)]["referred_table"] == "skills"
    assert foreign_keys[("skill_id",)]["options"].get("ondelete") == "CASCADE"
    assert foreign_keys[("granted_by",)]["referred_table"] == "users"
    share_indexes = {index["name"]: index for index in inspector.get_indexes("skill_shares")}
    assert share_indexes["ix_skill_shares_audience"]["column_names"] == [
        "audience_type",
        "audience_id",
    ]
    assert share_indexes["ix_skill_shares_skill_id"]["column_names"] == ["skill_id"]
    # The partial expression index ux_skill_shares_active is not reflected on
    # SQLite; _assert_one_active_share_per_audience checks its behavior.
    skill_columns = {column["name"]: column for column in inspector.get_columns("skills")}
    assert skill_columns["package_id"]["nullable"]
    skill_indexes = {
        index["name"]: index["column_names"] for index in inspector.get_indexes("skills")
    }
    assert skill_indexes["ix_skills_package_id"] == ["package_id"]
    config_columns = {c["name"]: c for c in inspector.get_columns("package_configurations")}
    assert config_columns["dismissed_health_token"]["nullable"]


def _insert_share(conn, share_id: str, audience_type: str, audience_id: str | None, revoked=False):
    revoked_at = "'2026-12-02 08:00:00+00:00'" if revoked else "NULL"
    conn.execute(
        text(
            "INSERT INTO skill_shares (share_id, skill_id, audience_type, audience_id, "
            "granted_by, granted_at, revoked_at) VALUES (:share_id, 'skill_a', :type, :aid, "
            f"'alice@example.org', '2026-12-01 08:00:00+00:00', {revoked_at})"
        ),
        {"share_id": share_id, "type": audience_type, "aid": audience_id},
    )


def _assert_one_active_share_per_audience(conn) -> None:
    _insert_share(conn, "skshr_old", "project", "proj_x", revoked=True)
    _insert_share(conn, "skshr_1", "project", "proj_x")
    _insert_share(conn, "skshr_2", "instance", None)
    for share_id, audience_type, audience_id in (
        ("skshr_dup", "project", "proj_x"),
        ("skshr_dup", "instance", None),
    ):
        savepoint = conn.begin_nested()
        with pytest.raises(IntegrityError):
            _insert_share(conn, share_id, audience_type, audience_id)
        savepoint.rollback()
    _insert_share(conn, "skshr_3", "project", "proj_y")


def _run(conn, step: str) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        getattr(importlib.import_module(MIGRATION), step)()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_skill_shares_migration(tmp_path, backend, upgrade_path):
    schema = f"skill_shares_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def skills(conn) -> list[tuple]:
        return list(conn.execute(text("SELECT skill_id, name, owner_email FROM skills")))

    def exercise(conn):
        _previous_schema(conn)
        before = skills(conn)
        if upgrade_path != "alembic":
            ensure_skill_shares_and_store(conn)
            ensure_skill_shares_and_store(conn)
        if upgrade_path != "bootstrap":
            _run(conn, "upgrade")
            _run(conn, "upgrade")
        _assert_current(conn)
        assert skills(conn) == before
        _assert_one_active_share_per_audience(conn)
        shares = list(conn.execute(text("SELECT share_id FROM skill_shares ORDER BY share_id")))
        ensure_skill_shares_and_store(conn)
        _run(conn, "upgrade")
        _assert_current(conn)
        assert (
            list(conn.execute(text("SELECT share_id FROM skill_shares ORDER BY share_id")))
            == shares
        )
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade")
        inspector = inspect(conn)
        assert "skill_shares" not in inspector.get_table_names()
        assert "package_id" not in {c["name"] for c in inspector.get_columns("skills")}
        assert "dismissed_health_token" not in {
            c["name"] for c in inspector.get_columns("package_configurations")
        }
        assert skills(conn) == before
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
async def test_full_schema_bootstrap_twice_has_skill_shares(tmp_path, backend):
    from cognis.bootstrap import run_schema_bootstrap

    schema = f"skill_shares_full_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)
    try:
        await run_schema_bootstrap(engine)
        await run_schema_bootstrap(engine)
        async with engine.begin() as conn:
            await conn.run_sync(_assert_current)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
