from __future__ import annotations

import importlib
import os
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.bootstrap import _ensure_notification_inbox

_NOTICE_COLUMNS = {
    "severity",
    "dedupe_key",
    "subject",
    "resolved_at",
    "occurrence",
    "audience",
    "fix_admitted_occurrence",
    "fix_turn_id",
    "fix_agent_id",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic", "bootstrap_then_alembic"])
async def test_system_notice_schema_upgrade_keeps_existing_entries(tmp_path, backend, upgrade_path):
    admin = None
    schema = f"notice_schema_{uuid.uuid4().hex}"
    if backend == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/schema.db")

    def exercise(conn):
        # The inbox as it was before system notices, with one existing entry.
        conn.execute(text("CREATE TABLE users (email VARCHAR PRIMARY KEY)"))
        conn.execute(text("INSERT INTO users (email) VALUES ('existing@example.com')"))
        with Operations.context(MigrationContext.configure(conn)):
            importlib.import_module(
                "cognis.store.migrations.versions.156_notification_inbox"
            ).upgrade()
        conn.execute(
            text(
                "INSERT INTO inbox_notifications "
                "(notification_id, user_email, kind, title, body, href, created_at) VALUES "
                "('inbox_1', 'existing@example.com', 'sharing.agent.shared', 't', 'b', '/', "
                "CURRENT_TIMESTAMP), "
                "('inbox_2', 'existing@example.com', 'sharing.agent.shared', 't', 'b', '/', "
                "CURRENT_TIMESTAMP)"
            )
        )
        migration = importlib.import_module(
            "cognis.store.migrations.versions.257_system_notices_and_doctor"
        )
        if upgrade_path != "alembic":
            _ensure_notification_inbox(conn)
            _ensure_notification_inbox(conn)
        if upgrade_path != "bootstrap":
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
        columns = {column["name"] for column in inspect(conn).get_columns("inbox_notifications")}
        assert columns >= _NOTICE_COLUMNS
        indexes = {i["name"]: i for i in inspect(conn).get_indexes("inbox_notifications")}
        assert indexes["ux_inbox_user_dedupe"]["unique"]
        assert {c["name"] for c in inspect(conn).get_columns("doctor_reports")} == {
            "user_email",
            "generation",
            "run_id",
            "status",
            "checks",
            "started_at",
            "finished_at",
        }
        # Earlier entries have no dedupe key and count as a first occurrence.
        assert conn.execute(
            text("SELECT occurrence, dedupe_key FROM inbox_notifications ORDER BY 1")
        ).all() == [(1, None), (1, None)]
        # A report row written without a generation starts at the first one.
        conn.execute(
            text(
                "INSERT INTO doctor_reports (user_email, run_id, status, checks, started_at) "
                "VALUES ('existing@example.com', 'r', 'passed', '[]', CURRENT_TIMESTAMP)"
            )
        )
        assert conn.execute(text("SELECT generation FROM doctor_reports")).scalar_one() == 1
        # A personal system notice and one for administrators only.
        conn.execute(
            text(
                "INSERT INTO inbox_notifications "
                "(notification_id, user_email, kind, title, body, href, created_at, "
                "dedupe_key, occurrence, audience) VALUES "
                "('inbox_3', 'existing@example.com', 'hook.disabled', 't', 'b', '/', "
                "CURRENT_TIMESTAMP, 'hook:nightly', 1, NULL), "
                "('inbox_4', 'existing@example.com', 'doctor.check_failed', 't', 'b', '/', "
                "CURRENT_TIMESTAMP, 'doctor:service.intaris', 1, 'admins')"
            )
        )
        if upgrade_path != "bootstrap":
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
                migration.downgrade()
            inspector = inspect(conn)
            assert "doctor_reports" not in inspector.get_table_names()
            remaining = {column["name"] for column in inspector.get_columns("inbox_notifications")}
            assert not _NOTICE_COLUMNS & remaining
            # Code before 257 cannot tell who may see a notice: restricted ones go.
            assert conn.execute(
                text("SELECT notification_id FROM inbox_notifications ORDER BY 1")
            ).scalars().all() == ["inbox_1", "inbox_2", "inbox_3"]

    try:
        async with engine.begin() as conn:
            await conn.run_sync(exercise)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()
