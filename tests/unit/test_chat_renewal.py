from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cognis.bootstrap import run_schema_bootstrap
from cognis.core.chat_renewal import ChatRenewalOutcome, ChatRenewalSweep
from cognis.models.session import SessionModel
from cognis.runtime_context import current_agent_id, current_user_email
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.database import create_engine, create_session_factory
from cognis.store.direct_turns import DirectTurnStore, conversation_lease_key
from cognis.store.models import Conversation
from cognis.store.models import Session as SessionRow
from cognis.store.project_queries import list_quiet_long_lived_conversations
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_session,
    create_user,
    update_conversation_active_session,
)

USER = "user@example.com"
TURN_OWNER = "controller-a:boot-a"


async def _database(
    tmp_path: Path,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'renewal.db'}")
    await run_schema_bootstrap(engine)
    session_factory = create_session_factory(engine)
    async with session_factory() as session:
        await create_user(session, email=USER, name="User", password_hash="hash")
        await create_agent(
            session, agent_id="agent-1", owner_email=USER, name="Agent", status="active"
        )
        await session.commit()
    return engine, session_factory


async def _chat(
    session_factory: async_sessionmaker[AsyncSession],
    conversation_id: str,
    *,
    last_message_at: datetime,
    session_started_at: datetime,
    context_type: str = "web",
    context_ref: str | None = None,
    context_data: dict[str, object] | None = None,
) -> None:
    if context_ref is None and context_type == "web":
        context_ref = f"web:agent_direct:{USER}:{conversation_id}"
    async with session_factory() as session:
        await create_conversation(
            session,
            USER,
            "agent-1",
            context_type,
            conversation_id=conversation_id,
            context_ref=context_ref,
            context_data=context_data,
        )
        await create_session(
            session, conversation_id, USER, "agent-1", session_id=f"{conversation_id}-s"
        )
        await update_conversation_active_session(session, conversation_id, f"{conversation_id}-s")
        await session.execute(
            update(Conversation)
            .where(Conversation.conversation_id == conversation_id)
            .values(last_message_at=last_message_at)
        )
        await session.execute(
            update(SessionRow)
            .where(SessionRow.session_id == f"{conversation_id}-s")
            .values(started_at=session_started_at)
        )
        await session.commit()


@pytest.mark.asyncio
async def test_quiet_long_lived_chats_with_a_used_day_old_session_are_listed(
    tmp_path: Path,
) -> None:
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )
        await _chat(
            session_factory,
            "signal",
            context_type="signal",
            context_ref="signal:chat-1",
            last_message_at=now - timedelta(hours=7),
            session_started_at=now - timedelta(hours=30),
        )
        await _chat(
            session_factory,
            "chatting",
            context_ref=f"web:user:{USER}:default",
            last_message_at=now - timedelta(hours=1),
            session_started_at=now - timedelta(days=2),
        )
        await _chat(
            session_factory,
            "young-session",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(hours=10),
        )
        await _chat(
            session_factory,
            "unused-session",
            last_message_at=now - timedelta(days=3),
            session_started_at=now - timedelta(days=2),
        )
        await _chat(
            session_factory,
            "topic",
            context_ref="web:topic:abc",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )
        await _chat(
            session_factory,
            "managed",
            context_type="agent_work",
            context_ref="conv-parent",
            context_data={"kind": "agent_work"},
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )

        async with session_factory() as session:
            listed = await list_quiet_long_lived_conversations(
                session,
                quiet_since=now - timedelta(hours=6),
                session_started_before=now - timedelta(hours=20),
                limit=10,
            )

        assert [conversation_id for conversation_id, _ in listed] == ["signal", "main"]
    finally:
        await engine.dispose()


class _RenewingAgentLoop:
    """Records renewals and what the conversation lease allowed meanwhile."""

    def __init__(self, leases: DatabaseLeaseStore, *, revoke: bool = False) -> None:
        self._leases = leases
        self._revoke = revoke
        self.calls: list[dict[str, Any]] = []
        self.turn_could_claim: list[bool] = []
        self.tenants: list[tuple[str | None, str | None]] = []
        self.during_renewal: Any = None
        self.observed: list[Any] = []

    async def run_idle_checkpoint_compaction(self, **kwargs: Any) -> SessionModel | None:
        session = kwargs["session"]
        conversation_id = session.conversation_id
        self.calls.append(kwargs)
        # Intaris resolves the chat's streams from the bound tenant.
        self.tenants.append((current_user_email.get(), current_agent_id.get()))
        claimed = await self._leases.acquire(
            conversation_lease_key(conversation_id), TURN_OWNER, ttl_seconds=30
        )
        self.turn_could_claim.append(claimed is not None)
        if self.during_renewal is not None:
            self.observed.append(await self.during_renewal(conversation_id))
        if self._revoke:
            await self._leases.revoke(conversation_lease_key(conversation_id))
        await kwargs["fence"].assert_current()
        return session.model_copy(update={"session_id": "renewed"})


def _scheduler(session_factory: async_sessionmaker[AsyncSession], agent_loop: object) -> Any:
    from cognis.core.agent_loop import PauseWaiter
    from cognis.core.events import EventBus
    from cognis.core.turn_scheduler import TurnScheduler

    scheduler = TurnScheduler(
        session_factory=session_factory,
        workflow_engine=SimpleNamespace(),
        decision_engine=SimpleNamespace(),
        task_queue=SimpleNamespace(),
        session_manager=SimpleNamespace(),
        session_cache=SimpleNamespace(),
        compaction_strategy=SimpleNamespace(),
        agent_loop=agent_loop,
        pause_waiter=PauseWaiter(),
        notification_service=SimpleNamespace(),
        providers=SimpleNamespace(),
        artifact_store=SimpleNamespace(),
        workflow_registry=SimpleNamespace(),
        event_bus=EventBus(),
    )
    scheduler._direct_turn_store = DirectTurnStore(session_factory)
    scheduler._controller_runtime = SimpleNamespace(
        controller_id="controller-a", incarnation_id="boot-a"
    )
    return scheduler


@pytest.mark.asyncio
async def test_quiet_chat_renews_while_holding_the_conversation_turn_lease(
    tmp_path: Path,
) -> None:
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )
        leases = DatabaseLeaseStore(session_factory)
        agent_loop = _RenewingAgentLoop(leases)
        scheduler = _scheduler(session_factory, agent_loop)

        outcome = await scheduler.renew_quiet_chat_session("main")

        assert outcome == "renewed"
        (call,) = agent_loop.calls
        assert call["session"].session_id == "main-s"
        assert call["min_events"] == 20
        assert call["fence"].lease.resource_key == conversation_lease_key("main")
        assert agent_loop.tenants == [(USER, "agent-1")]
        # No turn could start during the renewal; afterwards one can.
        assert agent_loop.turn_could_claim == [False]
        assert await leases.acquire(conversation_lease_key("main"), TURN_OWNER, ttl_seconds=30)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["queued_turn", "running_turn", "recent_activity"])
async def test_quiet_chat_renewal_waits_for_turns(tmp_path: Path, blocker: str) -> None:
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        last_activity = now - timedelta(minutes=10 if blocker == "recent_activity" else 480)
        await _chat(
            session_factory,
            "main",
            last_message_at=last_activity,
            session_started_at=now - timedelta(days=2),
        )
        leases = DatabaseLeaseStore(session_factory)
        agent_loop = _RenewingAgentLoop(leases)
        scheduler = _scheduler(session_factory, agent_loop)
        if blocker == "queued_turn":
            await scheduler._direct_turn_store.admit(
                conversation_id="main",
                session_id="main-s",
                agent_id="agent-1",
                user_id=USER,
                idempotency_scope=f"web:main:{USER}",
                idempotency_key="good-morning",
                payload={"schema_version": 1, "content": "good morning", "attachments": []},
            )
        if blocker == "running_turn":
            assert await leases.acquire(conversation_lease_key("main"), TURN_OWNER, ttl_seconds=30)

        outcome = await scheduler.renew_quiet_chat_session("main")

        assert outcome == ("not_due" if blocker == "recent_activity" else "busy")
        assert agent_loop.calls == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_quiet_chat_renewal_that_loses_the_lease_is_not_reported_as_renewed(
    tmp_path: Path,
) -> None:
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )
        agent_loop = _RenewingAgentLoop(DatabaseLeaseStore(session_factory), revoke=True)
        scheduler = _scheduler(session_factory, agent_loop)

        assert await scheduler.renew_quiet_chat_session("main") == "busy"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_history_commands_wait_while_a_chat_renews(tmp_path: Path) -> None:
    from cognis.core.commands import CommandDispatcher
    from cognis.models.agent import AgentDefinition
    from cognis.models.session import ConversationContext, ConversationModel

    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=now - timedelta(hours=8),
            session_started_at=now - timedelta(days=2),
        )
        agent_loop = _RenewingAgentLoop(DatabaseLeaseStore(session_factory))
        scheduler = _scheduler(session_factory, agent_loop)
        dispatcher = CommandDispatcher(
            session_factory=session_factory,
            session_manager=SimpleNamespace(),
            session_cache=SimpleNamespace(),
            compaction_strategy=SimpleNamespace(),
            providers=SimpleNamespace(),
            pause_waiter=SimpleNamespace(),
            notification_service=SimpleNamespace(),
            turn_scheduler=scheduler,
        )
        conversation = ConversationModel(
            conversation_id="main",
            user_email=USER,
            agent_id="agent-1",
            context=ConversationContext(type="web", ref=f"web:agent_direct:{USER}:main"),
            active_session_id="main-s",
        )
        session = SessionModel(
            session_id="main-s",
            conversation_id="main",
            user_email=USER,
            agent_id="agent-1",
            intaris_session_id="main-s",
        )
        agent = AgentDefinition(agent_id="agent-1", name="Agent", owner_email=USER)

        async def history_commands(_: str) -> list[Any]:
            return [
                await dispatcher.dispatch(
                    command,
                    conversation=conversation,
                    session=session,
                    agent=agent,
                    user_email=USER,
                )
                for command in ("/fork", "/undo")
            ]

        agent_loop.during_renewal = history_commands
        assert await scheduler.renew_quiet_chat_session("main") == "renewed"

        ((fork, undo),) = agent_loop.observed
        assert (fork.type, fork.data) == ("error", {"code": "chat_renewing"})
        assert (undo.type, undo.data) == ("error", {"code": "chat_renewing"})
        assert await scheduler.chat_renewal_in_progress("main") is False
    finally:
        await engine.dispose()


class _RecordingScheduler:
    def __init__(self, outcomes: list[ChatRenewalOutcome]) -> None:
        self._outcomes = outcomes
        self.renewed: list[str] = []

    async def long_lived_chat_renewal_settings(self) -> tuple[int, int]:
        return 6 * 3600, 20

    async def renew_quiet_chat_session(self, conversation_id: str) -> ChatRenewalOutcome:
        self.renewed.append(conversation_id)
        return self._outcomes.pop(0) if self._outcomes else "not_renewed"


@pytest.mark.asyncio
async def test_sweep_retries_a_chat_it_could_not_renew_only_after_new_activity(
    tmp_path: Path,
) -> None:
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=now - timedelta(hours=9),
            session_started_at=now - timedelta(days=2),
        )
        scheduler = _RecordingScheduler(["not_renewed", "busy"])
        sweep = ChatRenewalSweep(session_factory=session_factory, scheduler=scheduler)

        await sweep.sweep()
        await sweep.sweep()
        assert scheduler.renewed == ["main"]

        async with session_factory() as session:
            await session.execute(
                update(Conversation)
                .where(Conversation.conversation_id == "main")
                .values(last_message_at=now - timedelta(hours=7))
            )
            await session.commit()
        await sweep.sweep()
        await sweep.sweep()

        # New activity makes it eligible again; a busy chat also waits.
        assert scheduler.renewed == ["main", "main"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sweep_reaches_chats_behind_a_full_page_of_deferred_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cognis.core.chat_renewal as chat_renewal

    monkeypatch.setattr(chat_renewal, "_SWEEP_PAGE_SIZE", 2)
    monkeypatch.setattr(chat_renewal, "_SWEEP_RENEWALS_PER_PASS", 2)
    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        for conversation_id, quiet_hours in (("recent-1", 7), ("recent-2", 8), ("older", 9)):
            await _chat(
                session_factory,
                conversation_id,
                last_message_at=now - timedelta(hours=quiet_hours),
                session_started_at=now - timedelta(days=2),
            )
        scheduler = _RecordingScheduler(["busy", "not_renewed", "renewed"])
        sweep = ChatRenewalSweep(session_factory=session_factory, scheduler=scheduler)

        await sweep.sweep()
        await sweep.sweep()

        assert scheduler.renewed == ["recent-1", "recent-2", "older"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sweep_keeps_deferrals_it_did_not_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cognis.core.chat_renewal as chat_renewal

    engine, session_factory = await _database(tmp_path)
    now = datetime.now(UTC)
    try:
        await _chat(
            session_factory,
            "older",
            last_message_at=now - timedelta(hours=9),
            session_started_at=now - timedelta(days=2),
        )
        scheduler = _RecordingScheduler([])
        sweep = ChatRenewalSweep(session_factory=session_factory, scheduler=scheduler)
        await sweep.sweep()

        # Two chats become due ahead of it while the pass budget is one chat.
        monkeypatch.setattr(chat_renewal, "_SWEEP_RENEWALS_PER_PASS", 1)
        for conversation_id, quiet_hours in (("new-1", 7), ("new-2", 8)):
            await _chat(
                session_factory,
                conversation_id,
                last_message_at=now - timedelta(hours=quiet_hours),
                session_started_at=now - timedelta(days=2),
            )
        for _ in range(3):
            await sweep.sweep()

        assert scheduler.renewed == ["older", "new-1", "new-2"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "retry_after"),
    [
        # Nothing ran: try again soon.
        ("busy", timedelta(hours=1)),
        # A renewal ran and may have left a notice in the chat: retry rarely,
        # so a lasting failure adds a few notices a day, not one an hour.
        ("not_renewed", timedelta(hours=6)),
    ],
)
async def test_sweep_retries_renewals_that_ran_rarely(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: ChatRenewalOutcome,
    retry_after: timedelta,
) -> None:
    import cognis.core.chat_renewal as chat_renewal

    clock = [datetime.now(UTC)]

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return clock[0]

    monkeypatch.setattr(chat_renewal, "datetime", _Clock)
    engine, session_factory = await _database(tmp_path)
    try:
        await _chat(
            session_factory,
            "main",
            last_message_at=clock[0] - timedelta(hours=9),
            session_started_at=clock[0] - timedelta(days=2),
        )
        scheduler = _RecordingScheduler([first, "renewed"])
        sweep = ChatRenewalSweep(session_factory=session_factory, scheduler=scheduler)

        start = clock[0]
        await sweep.sweep()
        clock[0] = start + retry_after - timedelta(minutes=10)
        await sweep.sweep()
        assert scheduler.renewed == ["main"]

        clock[0] = start + retry_after + timedelta(minutes=10)
        await sweep.sweep()
        assert scheduler.renewed == ["main", "main"]
    finally:
        await engine.dispose()
