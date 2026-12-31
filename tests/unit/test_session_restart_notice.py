"""Controller restart notices: only for work the restart interrupted, on SQLite and PostgreSQL."""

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
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from cognis.core.events import EventBus, EventType
from cognis.core.session import SessionManager
from cognis.core.task_execution import TaskExecutionStore
from cognis.store import queries
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.database import create_session_factory
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.models import (
    Agent,
    Base,
    Conversation,
    DirectTurnRequestRow,
    Schedule,
    ScheduleFireRow,
    Session,
    StepRun,
    Task,
    User,
)
from cognis.store.schedule_fires import schedule_lease_key

CANCELLED = "cancelled"
DRAINED = {"phase": "cancelled_during_controller_drain"}
OWNER = "owner@example.com"
AGENT = "agent-1"
DEAD_OWNER = "cognis-0:boot-old"
NOTICE = (
    "The controller restarted while this session was active. "
    "Saved work is preserved; resume the session if needed."
)


class _Guardrails:
    """Records notices once per idempotency key, as Intaris does."""

    def __init__(self) -> None:
        self.notices: list[str] = []
        self.keys: set[str] = set()

    async def record_events(
        self, session_id: str, events: list[Any], idempotency_key: str, **_: object
    ) -> object:
        if idempotency_key in self.keys:
            return SimpleNamespace(ok=True, count=0)
        self.keys.add(idempotency_key)
        self.notices.extend(
            session_id for event in events if event.data.get("event") == "session_recovered"
        )
        return SimpleNamespace(ok=True, count=len(events))

    async def update_session_status(
        self, session_id: str, status: str, *_: object, **__: object
    ) -> None:
        return None


class _Cache:
    async def evict(self, session_id: str) -> bool:
        return True


class _Controller:
    """One controller's session manager and what it showed people."""

    def __init__(
        self, factory: async_sessionmaker[AsyncSession], guardrails: _Guardrails | None = None
    ) -> None:
        self.guardrails = guardrails or _Guardrails()
        self.events: list[Any] = []
        bus = EventBus()

        async def capture(event: Any) -> None:
            self.events.append(event)

        bus.subscribe_all(capture)
        providers = SimpleNamespace(guardrails=self.guardrails, memory=object(), llm=object())
        self.manager = SessionManager(factory, providers, _Cache(), event_bus=bus)

    async def start(self) -> list[str]:
        return await self.manager.recover_stale_sessions(stale_after_seconds=300)

    def announced(self) -> list[str]:
        return [
            event.data["session_id"]
            for event in self.events
            if event.type == EventType.SESSION_RECOVERED and event.data["message"] == NOTICE
        ]

    def follow_ups(self) -> list[Any]:
        return [event for event in self.events if event.type == EventType.FOLLOW_UP_TURN_REQUESTED]


@pytest.fixture(params=["sqlite", "postgres"])
async def factory(
    request: pytest.FixtureRequest, tmp_path: Any
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    admin: AsyncEngine | None = None
    schema_name = f"restart_notice_{uuid.uuid4().hex}"
    if request.param == "sqlite":
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/restart.db")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        pg_url = make_url(url).set(drivername="postgresql+asyncpg")
        admin = create_async_engine(pg_url)
        async with admin.begin() as connection:
            await connection.execute(sa_schema.CreateSchema(schema_name))
        engine = create_async_engine(
            pg_url, connect_args={"server_settings": {"search_path": schema_name}}
        )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session_factory = create_session_factory(engine)
        async with session_factory() as db:
            db.add(User(email=OWNER, name="Owner", password_hash="hash"))
            await db.flush()
            db.add(Agent(agent_id=AGENT, owner_email=OWNER, name="Agent", status="active"))
            await db.commit()
        yield session_factory
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema_name, cascade=True))
            await admin.dispose()


async def _seed_chat(
    factory: async_sessionmaker[AsyncSession],
    session_id: str,
    *,
    conversation_id: str,
    parent_session_id: str | None = None,
    delegation_mode: str | None = None,
    status: str = "active",
    activity_scope_id: str | None = None,
    context_type: str = "web",
    context_ref: str | None = None,
    turns: tuple[tuple[Any, ...], ...] = (),
) -> None:
    """Seed a session whose status last changed twenty minutes ago, with its direct turns.

    A turn is ``(status, outcome)`` or ``(status, outcome, claimed)``; by default
    every turn except a queued one was taken up by a controller.
    """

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
                activity_scope_id=activity_scope_id or session_id,
                conversation_id=conversation_id,
                parent_session_id=parent_session_id,
                delegation_mode=delegation_mode,
                user_email=OWNER,
                agent_id=AGENT,
                status=status,
                started_at=long_ago,
                updated_at=long_ago,
            )
        )
        for index, (turn_status, outcome, *rest) in enumerate(turns):
            claimed = rest[0] if rest else turn_status != "queued"
            db.add(
                DirectTurnRequestRow(
                    conversation_id=conversation_id,
                    session_id=session_id,
                    agent_id=AGENT,
                    user_id=OWNER,
                    idempotency_scope=conversation_id,
                    idempotency_key=f"{session_id}-{index}",
                    admission_hash="hash",
                    payload_hash="hash",
                    payload={},
                    status=turn_status,
                    outcome=outcome,
                    claimed_at=long_ago if claimed else None,
                    fencing_token=1 if turn_status == "running" else None,
                    owner_controller_id="cognis-0" if turn_status == "running" else None,
                    owner_incarnation_id="boot-old" if turn_status == "running" else None,
                )
            )
            await db.flush()
        await db.commit()


async def _expired_lease(factory: async_sessionmaker[AsyncSession], key: str) -> None:
    """A controller that held ``key`` and died without releasing it."""

    assert await DatabaseLeaseStore(factory).acquire(key, DEAD_OWNER, ttl_seconds=0.05)


async def _statuses(factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    async with factory() as db:
        rows = (await db.execute(Session.__table__.select())).all()
    return {row.session_id: row.status for row in rows}


@pytest.mark.asyncio
async def test_open_chat_between_turns_gets_no_restart_notice(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_chat(
        factory,
        "resting-chat",
        conversation_id="conv-resting",
        turns=(("completed", None), ("failed", None), ("completed", None)),
    )
    # A drain stopped an earlier turn; the person has chatted since.
    await _seed_chat(
        factory,
        "resumed-chat",
        conversation_id="conv-resumed",
        turns=((CANCELLED, DRAINED), ("completed", None)),
    )
    # A drain stopped a turn, then the person started over with /new: the
    # reset root continues the conversation in a new activity scope.
    await _seed_chat(
        factory,
        "before-reset",
        conversation_id="conv-reset",
        status="completed",
        activity_scope_id="scope-before-reset",
        turns=((CANCELLED, DRAINED),),
    )
    await _seed_chat(factory, "after-reset", conversation_id="conv-reset")
    for conversation_id in ("conv-resting", "conv-resumed", "conv-reset"):
        await _expired_lease(factory, conversation_lease_key(conversation_id))
    await asyncio.sleep(0.2)

    controller = _Controller(factory)
    assert await controller.start() == []

    assert controller.guardrails.notices == []
    assert controller.announced() == []
    assert await _statuses(factory) == {
        "resting-chat": "idle",
        "resumed-chat": "idle",
        "before-reset": "completed",
        "after-reset": "idle",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        ("running", {"phase": "model_request"}),
        ("recoverable", {"phase": "controller_error"}),
        ("cancelled", {"phase": "cancelled_during_controller_drain"}),
    ],
    ids=["killed", "recoverable", "drained"],
)
async def test_chat_whose_turn_the_restart_stopped_is_recovered_and_announced_once(
    factory: async_sessionmaker[AsyncSession], status: str, outcome: dict[str, Any]
) -> None:
    await _seed_chat(
        factory,
        "busy-chat",
        conversation_id="conv-busy",
        turns=(("completed", None), (status, outcome)),
    )
    # Control: an open chat of the same age whose turns all settled.
    await _seed_chat(
        factory, "resting-chat", conversation_id="conv-resting", turns=(("completed", None),)
    )
    await _expired_lease(factory, conversation_lease_key("conv-busy"))
    await _expired_lease(factory, conversation_lease_key("conv-resting"))
    await asyncio.sleep(0.2)

    first = _Controller(factory)
    assert await first.start() == ["busy-chat"]
    assert first.guardrails.notices == ["busy-chat"]
    assert first.announced() == ["busy-chat"]
    assert await _statuses(factory) == {"busy-chat": "idle", "resting-chat": "idle"}

    # The next start finds nothing left to announce.
    second = _Controller(factory)
    assert await second.start() == []
    assert second.guardrails.notices == []
    assert second.announced() == []


@pytest.mark.asyncio
async def test_interrupted_turn_found_beside_later_activity_is_announced(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    # A drain stopped the running turn; the person had queued another turn and
    # cancelled it before it started.
    await _seed_chat(
        factory,
        "queued-after",
        conversation_id="conv-queued-after",
        turns=(("completed", None), (CANCELLED, DRAINED), (CANCELLED, None, False)),
    )
    # A drain stopped the turn in a root that compaction has since replaced.
    await _seed_chat(
        factory,
        "compacted",
        conversation_id="conv-compacted",
        status="completed",
        activity_scope_id="scope-compacted",
        turns=((CANCELLED, DRAINED),),
    )
    await _seed_chat(
        factory,
        "compacted-successor",
        conversation_id="conv-compacted",
        activity_scope_id="scope-compacted",
    )
    # A schedule precheck the stopped controller had claimed a fire for.
    async with factory() as db:
        db.add(
            Schedule(
                schedule_id="schedule-1",
                name="check",
                agent_id=AGENT,
                task_template={},
                created_by=OWNER,
            )
        )
        await db.flush()
        db.add(
            ScheduleFireRow(
                fire_id="fire-1",
                schedule_id="schedule-1",
                scheduled_fire_at=datetime.now(UTC) - timedelta(minutes=20),
                status="claimed",
            )
        )
        await db.commit()
    await _seed_chat(
        factory,
        "precheck",
        conversation_id="conv-precheck",
        context_type="task",
        context_ref="schedule-1",
    )
    await _expired_lease(factory, schedule_lease_key("schedule-1"))
    await asyncio.sleep(0.2)

    controller = _Controller(factory)
    assert sorted(await controller.start()) == ["compacted-successor", "precheck", "queued-after"]
    assert sorted(controller.guardrails.notices) == [
        "compacted-successor",
        "precheck",
        "queued-after",
    ]


@pytest.mark.asyncio
async def test_chat_interrupted_at_two_restarts_is_announced_each_time(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    intaris = _Guardrails()
    await _seed_chat(factory, "chat", conversation_id="conv-chat", turns=(("running", None),))
    assert await _Controller(factory, intaris).start() == ["chat"]

    # The person resumes; the next turn is cut off by the next restart.
    async with factory() as db:
        await queries.set_session_active(db, "chat")
        await db.execute(
            Session.__table__.update()
            .where(Session.session_id == "chat")
            .values(updated_at=datetime.now(UTC) - timedelta(minutes=20))
        )
        await db.execute(
            DirectTurnRequestRow.__table__.update()
            .where(DirectTurnRequestRow.conversation_id == "conv-chat")
            .values(status=CANCELLED, outcome=DRAINED)
        )
        await db.commit()
    await asyncio.sleep(0.01)
    assert await _Controller(factory, intaris).start() == ["chat"]

    assert intaris.notices == ["chat", "chat"]


@pytest.mark.asyncio
async def test_task_step_and_delegated_child_are_recovered_as_before(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_chat(factory, "step", conversation_id="conv-task")
    async with factory() as db:
        db.add(
            Task(task_id="task-1", created_by=OWNER, agent_id=AGENT, title="t", status="running")
        )
        await db.flush()
        db.add(
            StepRun(
                step_run_id="run-1",
                task_id="task-1",
                step_name="work",
                step_type="agent",
                status="running",
                agent_id=AGENT,
                conversation_id="conv-task",
                session_id="step",
            )
        )
        await db.commit()
    gone = TaskExecutionStore(
        factory,
        owner_id=DEAD_OWNER,
        max_active_global=4,
        max_active_per_agent=4,
        ttl_seconds=0.05,
    )
    assert await gone.claim_existing("task-1", statuses={"running"}, capacity=False)

    # A chat whose turn ended while a background delegate kept running.
    await _seed_chat(
        factory, "parent-chat", conversation_id="conv-parent", turns=(("completed", None),)
    )
    await _seed_chat(
        factory,
        "child",
        conversation_id="conv-parent",
        parent_session_id="parent-chat",
        delegation_mode="delegate_async",
    )
    # Control: an open chat of the same age with nothing running.
    await _seed_chat(
        factory, "resting-chat", conversation_id="conv-resting", turns=(("completed", None),)
    )
    await asyncio.sleep(0.2)

    controller = _Controller(factory)
    recovered = await controller.start()

    assert set(recovered) == {"step", "parent-chat", "child"}
    assert sorted(controller.announced()) == ["child", "parent-chat", "step"]
    assert await _statuses(factory) == {
        "step": "idle",
        "parent-chat": "idle",
        "child": "failed",
        "resting-chat": "idle",
    }
    [follow_up] = controller.follow_ups()
    assert follow_up.data["conversation_id"] == "conv-parent"


@pytest.mark.asyncio
async def test_controllers_starting_together_announce_an_interrupted_chat_once(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed_chat(factory, "busy-chat", conversation_id="conv-busy", turns=(("running", None),))
    await _seed_chat(
        factory, "lease-less", conversation_id="conv-lease-less", turns=(("queued", None),)
    )
    await _expired_lease(factory, conversation_lease_key("conv-busy"))
    await asyncio.sleep(0.2)

    # Both controllers list the stale sessions before either recovers one.
    listed = asyncio.Barrier(2)
    list_stale = queries.list_stale_active_sessions

    async def list_together(*args: Any, **kwargs: Any) -> list[Session]:
        rows = await list_stale(*args, **kwargs)
        await asyncio.wait_for(listed.wait(), 5)
        return rows

    monkeypatch.setattr(queries, "list_stale_active_sessions", list_together)
    first, second = _Controller(factory), _Controller(factory)
    results = await asyncio.wait_for(asyncio.gather(first.start(), second.start()), 20)

    assert sorted(results[0] + results[1]) == ["busy-chat", "lease-less"]
    assert sorted(first.guardrails.notices + second.guardrails.notices) == [
        "busy-chat",
        "lease-less",
    ]
    assert sorted(first.announced() + second.announced()) == ["busy-chat", "lease-less"]


@pytest.mark.asyncio
async def test_first_start_after_upgrade_idles_old_open_chats_without_notices(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    # The previous version left every chat's root active after its turns.
    for index in range(25):
        await _seed_chat(
            factory,
            f"old-chat-{index}",
            conversation_id=f"conv-old-{index}",
            turns=(("completed", None),) * (index % 3),
        )
        if index % 2:
            await _expired_lease(factory, conversation_lease_key(f"conv-old-{index}"))
    await _seed_chat(
        factory, "killed-chat", conversation_id="conv-killed", turns=(("running", None),)
    )
    await _expired_lease(factory, conversation_lease_key("conv-killed"))
    await asyncio.sleep(0.2)

    controller = _Controller(factory)
    assert await controller.start() == ["killed-chat"]

    assert controller.guardrails.notices == ["killed-chat"]
    assert controller.announced() == ["killed-chat"]
    assert set((await _statuses(factory)).values()) == {"idle"}
