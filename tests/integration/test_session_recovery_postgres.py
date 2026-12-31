"""Startup session recovery across controller replicas on PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import schema as sa_schema
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cognis.core.direct_turn_runtime import DIRECT_TURN_LEASE_SECONDS
from cognis.core.session import SessionManager
from cognis.core.task_execution import TaskExecutionStore, task_lease_key
from cognis.store import queries
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.database import create_session_factory
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.models import Base, Conversation, CoordinationLeaseRow, Session, StepRun
from cognis.store.schedule_fires import schedule_lease_key

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("COGNIS_TEST_POSTGRES_URL"),
        reason="COGNIS_TEST_POSTGRES_URL is not configured",
    ),
]

OWNER = "owner@example.com"
AGENT = "agent-1"


def _asyncpg_url() -> str:
    url = os.environ["COGNIS_TEST_POSTGRES_URL"]
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("COGNIS_TEST_POSTGRES_URL must use PostgreSQL with asyncpg")
    return url


class _Guardrails:
    async def record_events(self, session_id: str, events: list[Any], **_: object) -> object:
        return SimpleNamespace(ok=True, count=len(events))

    async def update_session_status(
        self, session_id: str, status: str, *_: object, **__: object
    ) -> None:
        return None


class _Cache:
    async def evict(self, session_id: str) -> bool:
        return True


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = _asyncpg_url()
    schema_name = f"cognis_session_recovery_{uuid.uuid4().hex}"
    admin_engine = create_async_engine(url)
    async with admin_engine.begin() as connection:
        await connection.execute(sa_schema.CreateSchema(schema_name))
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f'"{schema_name}"'}},
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session_factory = create_session_factory(engine)
        async with session_factory() as session:
            await queries.create_user(session, email=OWNER, name="Owner", password_hash="hash")
            await queries.create_agent(
                session, agent_id=AGENT, owner_email=OWNER, name="Agent", status="active"
            )
            await session.commit()
        yield session_factory
    finally:
        await engine.dispose()
        async with admin_engine.begin() as connection:
            await connection.execute(sa_schema.DropSchema(schema_name, cascade=True))
        await admin_engine.dispose()


async def _seed_session(
    factory: async_sessionmaker[AsyncSession],
    session_id: str,
    *,
    conversation_id: str,
    parent_session_id: str | None = None,
    previous_session_id: str | None = None,
    status: str = "active",
    task_id: str | None = None,
    context_type: str = "web",
    context_ref: str | None = None,
) -> None:
    """Seed a session whose status last changed twenty minutes ago."""

    long_ago = datetime.now(UTC) - timedelta(minutes=20)
    async with factory() as db:
        if await db.get(Conversation, conversation_id) is None:
            db.add(
                Conversation(
                    conversation_id=conversation_id,
                    user_email=OWNER,
                    agent_id=AGENT,
                    context_type=context_type,
                    context_ref=context_ref,
                )
            )
            await db.flush()
        db.add(
            Session(
                session_id=session_id,
                conversation_id=conversation_id,
                parent_session_id=parent_session_id,
                previous_session_id=previous_session_id,
                user_email=OWNER,
                agent_id=AGENT,
                status=status,
                started_at=long_ago,
                updated_at=long_ago,
            )
        )
        if task_id is not None:
            await queries.create_task(
                db,
                task_id=task_id,
                created_by=OWNER,
                agent_id=AGENT,
                title=task_id,
                status="running",
            )
            await db.flush()
            db.add(
                StepRun(
                    step_run_id=f"run-{task_id}",
                    task_id=task_id,
                    step_name="work",
                    step_type="agent",
                    status="running",
                    agent_id=AGENT,
                    conversation_id=conversation_id,
                    session_id=session_id,
                )
            )
        await db.commit()


async def _statuses(factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    async with factory() as db:
        rows = (await db.execute(Session.__table__.select())).all()
    return {row.session_id: row.status for row in rows}


def _replica_b(factory: async_sessionmaker[AsyncSession]) -> SessionManager:
    providers = SimpleNamespace(guardrails=_Guardrails(), memory=object(), llm=object())
    return SessionManager(factory, providers, _Cache())


@pytest.mark.asyncio
async def test_startup_sweep_keeps_sessions_another_live_replica_is_running(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    # Replica A runs these whose sessions last changed status long ago, and
    # keeps their leases current: a task step, a task step compaction moved to
    # a successor root its step run does not name yet, a direct turn and a
    # schedule precheck.
    await _seed_session(factory, "a-step", conversation_id="conv-a-task", task_id="task-a")
    await _seed_session(
        factory, "a-step-child", conversation_id="conv-a-task", parent_session_id="a-step"
    )
    await _seed_session(
        factory, "a-rotated", conversation_id="conv-a-rotated", status="completed", task_id="task-r"
    )
    await _seed_session(
        factory, "a-successor", conversation_id="conv-a-rotated", previous_session_id="a-rotated"
    )
    await _seed_session(factory, "a-chat", conversation_id="conv-a-chat")
    await _seed_session(
        factory,
        "a-precheck",
        conversation_id="conv-a-precheck",
        context_type="task",
        context_ref="sched-a",
    )
    replica_a = TaskExecutionStore(
        factory, owner_id="cognis-1:boot-a", max_active_global=4, max_active_per_agent=4
    )
    for task_id in ("task-a", "task-r"):
        assert await replica_a.claim_existing(task_id, statuses={"running"}, capacity=False)
    leases = DatabaseLeaseStore(factory)
    assert await leases.acquire(
        conversation_lease_key("conv-a-chat"),
        "cognis-1:boot-a",
        ttl_seconds=DIRECT_TURN_LEASE_SECONDS,
    )
    assert await leases.acquire(schedule_lease_key("sched-a"), "cognis-1:boot-a", ttl_seconds=60)

    # A previous incarnation ran this step, then stopped renewing its lease.
    await _seed_session(factory, "gone-step", conversation_id="conv-gone", task_id="task-gone")
    await _seed_session(
        factory, "gone-step-child", conversation_id="conv-gone", parent_session_id="gone-step"
    )
    gone = TaskExecutionStore(
        factory,
        owner_id="cognis-0:boot-old",
        max_active_global=4,
        max_active_per_agent=4,
        ttl_seconds=0.05,
    )
    assert await gone.claim_existing("task-gone", statuses={"running"}, capacity=False)
    await asyncio.sleep(0.2)

    # A chat between turns has no execution lease at all; nothing was interrupted.
    await _seed_session(factory, "resting-chat", conversation_id="conv-resting")

    recovered = await _replica_b(factory).recover_stale_sessions(stale_after_seconds=300)

    assert set(recovered) == {"gone-step", "gone-step-child"}
    assert await _statuses(factory) == {
        "a-step": "active",
        "a-step-child": "active",
        "a-rotated": "completed",
        "a-successor": "active",
        "a-chat": "active",
        "a-precheck": "active",
        "gone-step": "idle",
        "gone-step-child": "failed",
        "resting-chat": "idle",
    }


@pytest.mark.asyncio
async def test_takeover_of_an_expired_lease_waits_for_the_sweep_to_commit(
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_session(factory, "gone-step", conversation_id="conv-gone", task_id="task-gone")
    gone = TaskExecutionStore(
        factory,
        owner_id="cognis-0:boot-old",
        max_active_global=4,
        max_active_per_agent=4,
        ttl_seconds=0.05,
    )
    assert await gone.claim_existing("task-gone", statuses={"running"}, capacity=False)
    await asyncio.sleep(0.2)

    sweeping = asyncio.Event()
    finish_sweep = asyncio.Event()
    claim_idle = queries.claim_active_session_idle

    async def paused_claim_idle(*args: Any, **kwargs: Any) -> bool:
        sweeping.set()
        await finish_sweep.wait()
        return await claim_idle(*args, **kwargs)

    monkeypatch.setattr(queries, "claim_active_session_idle", paused_claim_idle)
    sweep = asyncio.create_task(_replica_b(factory).recover_stale_sessions(stale_after_seconds=300))
    await asyncio.wait_for(sweeping.wait(), 5)

    replica_c = TaskExecutionStore(
        factory, owner_id="cognis-1:boot-c", max_active_global=4, max_active_per_agent=4
    )
    takeover = asyncio.create_task(
        replica_c.claim_existing("task-gone", statuses={"running"}, capacity=False)
    )
    taken_over_mid_sweep, _ = await asyncio.wait({takeover}, timeout=0.5)
    finish_sweep.set()
    recovered = await asyncio.wait_for(sweep, 5)
    claim = await asyncio.wait_for(takeover, 5)

    assert not taken_over_mid_sweep, "a replica took over the step while the sweep was deciding"
    assert recovered == ["gone-step"]
    assert claim is not None
    # The new owner reads the committed recovery and reactivates the session itself.
    assert (await _statuses(factory))["gone-step"] == "idle"


@pytest.mark.asyncio
async def test_sweep_survives_a_deadlock_with_an_owner_whose_lease_expired(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_session(factory, "gone-step", conversation_id="conv-gone", task_id="task-gone")
    gone = TaskExecutionStore(
        factory,
        owner_id="cognis-0:boot-old",
        max_active_global=4,
        max_active_per_agent=4,
        ttl_seconds=0.05,
    )
    assert await gone.claim_existing("task-gone", statuses={"running"}, capacity=False)
    await asyncio.sleep(0.2)

    async def lock_waits() -> int:
        async with factory() as db:
            return int(await db.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted")))

    # The stalled owner locks its session row first and checks its lease last,
    # as root rotation does. Its long deadlock timeout makes the sweep the
    # transaction PostgreSQL aborts.
    async with factory() as stalled_owner:
        await stalled_owner.execute(text("SET LOCAL deadlock_timeout = '10s'"))
        await stalled_owner.execute(
            select(Session).where(Session.session_id == "gone-step").with_for_update()
        )
        sweep = asyncio.create_task(
            _replica_b(factory).recover_stale_sessions(stale_after_seconds=300)
        )
        async with asyncio.timeout(5):
            while not await lock_waits():
                await asyncio.sleep(0.02)
        await stalled_owner.execute(
            select(CoordinationLeaseRow)
            .where(CoordinationLeaseRow.resource_key == task_lease_key("task-gone"))
            .with_for_update()
        )
        await stalled_owner.commit()

    assert await asyncio.wait_for(sweep, 10) == ["gone-step"]
    assert (await _statuses(factory))["gone-step"] == "idle"
