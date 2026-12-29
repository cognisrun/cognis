"""Two replicas admitting and starting one agent's board work (core/work_slots.py, §9).

Each replica has its own engine and connection pool. They admit the same slot
concurrently and repeatedly while work finishes; the slot never holds more than
its limit and every queued task is admitted exactly once. Resumed work that came
back while its slot was full is started by concurrent claims only up to the limit.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.task_execution import TaskExecutionStore
from cognis.core.work_slots import admit_slot, waiting_slots, work_slot_key
from cognis.store import queries
from cognis.store.database import create_session_factory
from cognis.store.models import Base, Task

OWNER = "owner@example.com"
LIMIT = 2
WORK = 24


@asynccontextmanager
async def _two_replicas() -> AsyncIterator[list[Any]]:
    url = os.getenv("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    schema = f"work_slots_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    settings = {"server_settings": {"search_path": schema, "timezone": "UTC"}}
    engines = [create_async_engine(url, pool_size=6, connect_args=settings) for _ in range(2)]
    try:
        async with engines[0].begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield [create_session_factory(engine) for engine in engines]
    finally:
        for engine in engines:
            await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


@pytest.mark.asyncio
async def test_two_replicas_never_over_admit_a_slot() -> None:
    async with _two_replicas() as replicas:
        slot = work_slot_key(OWNER, "lineage_board", "agent_a")
        other = work_slot_key(OWNER, "lineage_board", "agent_b")
        async with replicas[0]() as db:
            await queries.create_user(db, OWNER, "Owner", "hash")
            for agent in ("agent_a", "agent_b"):
                await queries.create_agent(db, agent_id=agent, owner_email=OWNER, name=agent)
            for index in range(WORK):
                row = await queries.create_task(
                    db, created_by=OWNER, agent_id="agent_a", title=f"w{index}", status="queued"
                )
                row.work_slot, row.work_slot_limit = slot, LIMIT
            # Another agent's slot is independent and already full.
            for index in range(LIMIT):
                row = await queries.create_task(
                    db, created_by=OWNER, agent_id="agent_b", title=f"b{index}", status="running"
                )
                row.work_slot, row.work_slot_limit = other, LIMIT
            await db.commit()

        async def occupied() -> int:
            async with replicas[1]() as db:
                return int(
                    await db.scalar(
                        select(func.count())
                        .select_from(Task)
                        .where(Task.work_slot == slot, Task.status.in_(("ready", "running")))
                    )
                    or 0
                )

        admitted: Counter[str] = Counter()
        while True:
            results = await asyncio.gather(*(admit_slot(replicas[n % 2], slot) for n in range(8)))
            for result in results:
                admitted.update(result)
            assert await occupied() <= LIMIT
            # The admitted work finishes on either replica; the next round admits more.
            async with replicas[1]() as db:
                finished = await db.execute(
                    update(Task)
                    .where(Task.work_slot == slot, Task.status == "ready")
                    .values(status="completed")
                )
                await db.commit()
            if finished.rowcount == 0:
                break

        assert len(admitted) == WORK
        assert set(admitted.values()) == {1}
        assert await waiting_slots(replicas[0]) == []
        assert await admit_slot(replicas[0], other) == []


@pytest.mark.asyncio
async def test_two_replicas_start_resumed_work_only_up_to_the_slot_limit() -> None:
    async with _two_replicas() as replicas:
        slot = work_slot_key(OWNER, "lineage_board", "agent_a")
        async with replicas[0]() as db:
            await queries.create_user(db, OWNER, "Owner", "hash")
            await queries.create_agent(db, agent_id="agent_a", owner_email=OWNER, name="a")
            # Resolved waits put more of the slot's work back to ready than it may run.
            for index in range(3 * LIMIT):
                row = await queries.create_task(
                    db, created_by=OWNER, agent_id="agent_a", title=f"r{index}", status="ready"
                )
                row.work_slot, row.work_slot_limit = slot, LIMIT
            await db.commit()
        stores = [
            TaskExecutionStore(
                replica, owner_id=f"replica-{n}", max_active_global=50, max_active_per_agent=50
            )
            for n, replica in enumerate(replicas)
        ]

        claims = await asyncio.gather(*(stores[n % 2].claim_ready() for n in range(12)))

        started = [claim.task_id for claim in claims if claim is not None]
        assert len(started) == len(set(started)) == LIMIT
        async with replicas[1]() as db:
            running = await db.scalar(
                select(func.count())
                .select_from(Task)
                .where(Task.work_slot == slot, Task.status == "running")
            )
        assert running == LIMIT
