"""PostgreSQL row-lock coverage for concurrent dock pin changes and preference saves."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.user_preferences import UserPreferencesService
from cognis.store import queries
from cognis.store.database import create_session_factory
from cognis.store.models import Base


@pytest.mark.asyncio
async def test_concurrent_first_dock_pins_all_stay() -> None:
    url = os.getenv("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    schema = f"dock_pins_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        url,
        pool_size=10,
        connect_args={"server_settings": {"search_path": schema, "timezone": "UTC"}},
    )
    factory = create_session_factory(engine)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with factory() as session:
            await queries.create_user(session, "owner@example.com", "Owner", "hash")
            for index in range(8):
                await queries.create_agent(
                    session, agent_id=f"a{index}", owner_email="owner@example.com", name=f"a{index}"
                )
            await session.commit()
        service = UserPreferencesService(factory, None)
        items = [f"agent:a{index}" for index in range(8)]

        # No preferences row exists yet: every writer starts from the defaults.
        await asyncio.gather(*(service.pin("owner@example.com", item) for item in items))

        assert sorted(await service.dock_pins("owner@example.com")) == items
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()
