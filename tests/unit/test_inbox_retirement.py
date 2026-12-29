"""Retiring the inbox entry agent comment replies used to stage."""

from __future__ import annotations

import importlib
import os
from datetime import UTC, datetime

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.store.inbox_retirement import retire_comment_reply_notifications
from cognis.store.models import Base, InboxNotificationRow, User

USER = "alice@example.com"

KEPT = {
    ("inbox_app_1", "agent_contact", "Message from Scout"),
    ("inbox_share_1", "sharing.agent.shared", "Agent shared with you"),
    ("inbox_other_1", "provider_monitor", "Scout asks about your comment draft"),
}
RETIRED = {
    ("inbox_reply_1", "agent_contact", "Scout asks about your comment"),
    ("inbox_reply_2", "agent_contact", "Riker asks about your comment"),
}


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_comment_reply_entries_are_removed_and_other_entries_stay(upgrade_path, database):
    if database == "sqlite":
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        engine = create_async_engine(url)
    async with engine.begin() as connection:
        if database == "postgresql":
            await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(User(email=USER, name="Alice"))
        await db.flush()
        for notification_id, kind, title in KEPT | RETIRED:
            db.add(
                InboxNotificationRow(
                    notification_id=notification_id,
                    user_email=USER,
                    kind=kind,
                    title=title,
                    body="text",
                    href="/notifications",
                    created_at=datetime.now(UTC),
                )
            )
        await db.commit()

    removed: list[int] = []

    def upgrade(connection):
        if upgrade_path == "bootstrap":
            removed.append(retire_comment_reply_notifications(connection))
        else:
            migration = importlib.import_module(
                "cognis.store.migrations.versions.226_retire_comment_reply_notifications"
            )
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()

    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
        await connection.run_sync(upgrade)
    if upgrade_path == "bootstrap":
        assert removed == [2, 0]
    async with factory() as db:
        left = {
            (row.notification_id, row.kind, row.title)
            for row in (await db.scalars(select(InboxNotificationRow))).all()
        }
    assert left == KEPT
    await engine.dispose()
