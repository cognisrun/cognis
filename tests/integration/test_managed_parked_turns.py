"""A managed worker parked on a limit is visible to the agent that controls it.

The turn scheduler, its durable store and the managed conversation tools are real;
only the model and the transcript writes are scripted.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from cognis.core.agent_loop import OrchestrationMode, PauseWaiter
from cognis.core.controller_runtime import ControllerRuntime
from cognis.core.events import EventBus
from cognis.core.follow_up_currency import FollowUpCurrencyRegistry
from cognis.core.followups import FollowUpOriginKind
from cognis.core.parked_turns import parked_turn_follow_up_check
from cognis.core.turn_scheduler import TurnScheduler
from cognis.core.work_items import WorkItemFilters, list_work_items
from cognis.models.session import EventAppendResult, EventReadResult
from cognis.models.tool import ToolCall
from cognis.models.workflow import StepOutput
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.database import create_engine
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.models import (
    Base,
    Conversation,
    DirectTurnRequestRow,
    FollowUpIntentRow,
    ManagedConversationLink,
)
from cognis.store.queries import create_session
from tests.unit.test_agent_loop import (
    _background_work_agent_loop,
    _background_work_ctx,
    _RecordingGuardrails,
    _seed_managed_profile_runtime,
)

LONG = 17 * 3600.0
# Long when the turn is parked, but less than five minutes are left at the first read.
BARELY_LONG = 300.05
SHORT = 120.0


def _limited(seconds: float, reason_class: str = "rate_limit") -> StepOutput:
    """What a model step returns when its provider asks for a later retry."""
    return StepOutput(
        summary="The model is unavailable",
        error="The model is unavailable",
        metadata={
            "model_error": {
                "provider_id": "provider-a",
                "model": "model-a",
                "reason_class": reason_class,
                "recoverable": True,
                "transient": True,
                "retry_after_seconds": seconds,
            }
        },
    )


async def _eventually(check: Callable[[], Awaitable[Any]], what: str) -> Any:
    for _ in range(500):
        value = await check()
        if value:
            return value
        await asyncio.sleep(0.02)
    raise AssertionError(f"never happened: {what}")


class Transcripts:
    """The event store all replicas share."""

    def __init__(self) -> None:
        self.events: dict[str, list[dict[str, Any]]] = {}

    async def record_events(
        self, *, session_id: str, events: list[Any], **_kwargs: Any
    ) -> EventAppendResult:
        stored = self.events.setdefault(session_id, [])
        first = len(stored) + 1
        for event in events:
            item = event.model_dump(mode="json") if hasattr(event, "model_dump") else dict(event)
            stored.append({**item, "seq": len(stored) + 1})
        return EventAppendResult(ok=True, count=len(events), first_seq=first, last_seq=len(stored))

    async def read_events(
        self, *, session_id: str, after_seq: int = 0, **_kwargs: Any
    ) -> EventReadResult:
        stored = self.events.get(session_id, [])
        return EventReadResult(events=stored[after_seq:], last_seq=len(stored), has_more=False)


class World:
    """One database with a controller chat and its worker."""

    def __init__(self, factory: Any, controller: Any, target: Any) -> None:
        self.factory = factory
        self.controller = controller.conversation_id
        self.target = target.conversation_id
        # What the worker's model answers next, then "Work is done".
        self.script: list[StepOutput] = []
        self.worker_attempts = 0
        self.controller_turns: list[Any] = []
        self.hold_controller: asyncio.Event | None = None
        self.replicas: list[Replica] = []
        self.transcripts = Transcripts()

    async def replica(self, name: str, *, runs_turns: bool = True) -> Replica:
        replica = Replica(self, name)
        self.replicas.append(replica)
        if runs_turns:
            await replica.scheduler.start_direct_turn_runtime()
        return replica

    async def link(self) -> ManagedConversationLink:
        async with self.factory() as db:
            link = await db.scalar(select(ManagedConversationLink))
        assert link is not None
        return link

    async def worker_turn(self) -> DirectTurnRequestRow | None:
        async with self.factory() as db:
            return await db.scalar(
                select(DirectTurnRequestRow)
                .where(DirectTurnRequestRow.conversation_id == self.target)
                .order_by(DirectTurnRequestRow.admission_order.desc())
                .limit(1)
            )

    async def parked(self, attempt: int = 1) -> DirectTurnRequestRow:
        async def check() -> DirectTurnRequestRow | None:
            row = await self.worker_turn()
            if row is None or row.status != "recoverable" or row.next_attempt_at is None:
                return None
            return row if row.attempt_count == attempt else None

        return await _eventually(check, f"parked at attempt {attempt}")

    async def released(self, replica: Replica) -> None:
        """The worker's last attempt is cleaned up, so another one can start."""

        async def check() -> bool:
            runtime = replica.scheduler._direct_turn_runtime
            return runtime is not None and self.target not in runtime._active

        await _eventually(check, "last attempt released")

    async def limit_resets(self, replica: Replica) -> None:
        await self.released(replica)
        async with self.factory() as db:
            await db.execute(
                update(DirectTurnRequestRow)
                .where(
                    DirectTurnRequestRow.conversation_id == self.target,
                    DirectTurnRequestRow.status == "recoverable",
                )
                .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            await db.commit()
        row = await self.worker_turn()
        assert row is not None
        # The process that parked the turn also keeps the delay on its own clock.
        await replica.scheduler._direct_turn_runtime.expedite(row.request_id)

    async def finished(self) -> None:
        async def check() -> bool:
            return (await self.link()).turn_state == "completed"

        await _eventually(check, "worker finished")

    async def intents(self) -> list[FollowUpIntentRow]:
        async with self.factory() as db:
            return list(
                await db.scalars(select(FollowUpIntentRow).order_by(FollowUpIntentRow.created_at))
            )

    async def told(self, statuses: list[str]) -> None:
        """The controller chat got exactly these follow-up turns, in this order."""

        async def check() -> bool:
            return len(self.controller_turns) >= len(statuses)

        await _eventually(check, f"controller turns {statuses}")
        await asyncio.sleep(0.2)
        assert [str(turn.status) for turn in self.controller_turns] == statuses


class Replica:
    """One controller process: its own scheduler and agent loop."""

    def __init__(self, world: World, name: str) -> None:
        self.world = world
        runtime = ControllerRuntime(name, incarnation_id="one", schema_compatible=True)
        runtime.mark_ready()
        currency = FollowUpCurrencyRegistry()
        currency.register(FollowUpOriginKind.OTHER, parked_turn_follow_up_check(world.factory))
        self.loop = _background_work_agent_loop(world.factory, guardrails=_RecordingGuardrails())
        self.scheduler = TurnScheduler(
            session_factory=world.factory,
            workflow_engine=SimpleNamespace(run_direct_turn=self._model),
            decision_engine=SimpleNamespace(decide=AsyncMock(return_value=None)),
            task_queue=SimpleNamespace(),
            session_manager=SimpleNamespace(),
            session_cache=SimpleNamespace(
                get_entry=Mock(return_value=SimpleNamespace(initialized=True, last_event_seq=0)),
                get_context_usage=Mock(return_value=None),
                append_recorded_events=AsyncMock(),
                refresh=AsyncMock(),
            ),
            compaction_strategy=SimpleNamespace(),
            agent_loop=self.loop,
            pause_waiter=PauseWaiter(),
            notification_service=SimpleNamespace(),
            providers=SimpleNamespace(guardrails=world.transcripts),
            artifact_store=SimpleNamespace(),
            workflow_registry=SimpleNamespace(),
            event_bus=EventBus(),
            controller_runtime=runtime,
            follow_up_currency=currency,
        )
        self.loop.set_turn_scheduler(self.scheduler)
        # The controller turn whose tool calls a test makes.
        self.controller_turn = _background_work_ctx(
            world.controller, context_ref="web:user:user@example.com:default"
        )
        self.controller_turn.turn_id = "controller-turn"

        async def prepared(*, conversation: Any, session: Any, **_kwargs: Any) -> Any:
            return conversation, session, False

        async def appended(**_kwargs: Any) -> tuple[bool, int]:
            return True, 1

        self.scheduler._prepare_idle_checkpoint_turn_cancellation_safe = prepared  # type: ignore[method-assign]
        self.scheduler._persist_admitted_user_message = appended  # type: ignore[method-assign]
        self.scheduler._prepare_tool_call_ledger_for_turn = AsyncMock(return_value=None)  # type: ignore[method-assign]

    async def _model(self, *, conversation: Any, follow_up: Any = None, **_kwargs: Any) -> Any:
        if conversation.conversation_id == self.world.target:
            self.world.worker_attempts += 1
            if self.world.script:
                return self.world.script.pop(0)
            return StepOutput(summary="Work is done", content="Work is done")
        if follow_up is not None:
            self.world.controller_turns.append(follow_up)
        if self.world.hold_controller is not None:
            await self.world.hold_controller.wait()
        return StepOutput(summary="Noted", content="Noted")

    async def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name != "agent_conversation_list":
            arguments = {"conversation_id": self.world.target, **arguments}
        result = await self.loop._handle_managed_conversation_tool(
            ToolCall(call_id=f"call-{uuid.uuid4().hex[:8]}", name=name, arguments=arguments),
            ctx=self.controller_turn,
        )
        return json.loads(result.output)

    async def status_block(self) -> str:
        reminder = await self.loop._build_background_work_status_reminder(
            _background_work_ctx(self.world.controller)
        )
        return str(reminder["content"]) if reminder else ""


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def world(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[World]:
    admin: AsyncEngine | None = None
    schema = f"parked_turns_{uuid.uuid4().hex}"
    if request.param == "postgresql":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'parked.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    controller, target = await _seed_managed_profile_runtime(factory)
    async with factory() as db:
        await create_session(
            db,
            controller.conversation_id,
            "user@example.com",
            "controller-agent",
            session_id="controller-session",
        )
        await db.execute(
            update(Conversation)
            .where(Conversation.conversation_id == controller.conversation_id)
            .values(active_session_id="controller-session")
        )
        await db.commit()
    world = World(factory, controller, target)
    try:
        yield world
    finally:
        if world.hold_controller is not None:
            world.hold_controller.set()
        for replica in world.replicas:
            await replica.scheduler.stop_follow_up_recovery()
            await replica.scheduler.stop_direct_turn_runtime()
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason_class", "reason", "words"),
    [
        ("rate_limit", "rate_limit", "rate limit is reached"),
        ("quota_exhausted", "quota", "quota is used up"),
        ("provider_5xx", "provider_outage", "provider is unavailable"),
    ],
)
async def test_every_view_of_parked_work_says_why_until_when_and_what_to_do(
    world: World, reason_class: str, reason: str, words: str
) -> None:
    replica = await world.replica("a")
    world.script = [_limited(LONG, reason_class)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    row = await world.parked()

    got = (await replica.tool("agent_conversation_get"))["conversation"]
    listed = (await replica.tool("agent_conversation_list"))["conversations"][0]
    refused = (await replica.tool("agent_conversation_retry"))["conversation"]
    for payload in (got, listed, refused):
        waiting = payload["waiting"]
        assert (waiting["reason"], waiting["turn_id"]) == (reason, row.turn_id)
        assert (waiting["provider_id"], waiting["model"]) == ("provider-a", "model-a")
        left = datetime.fromisoformat(waiting["until"]) - datetime.now(UTC)
        assert timedelta(hours=16, minutes=58) < left <= timedelta(hours=17)
        assert words in waiting["summary"]
        action = payload["recommended_action"]
        steps = [
            action.index(step)
            for step in (
                "wait",
                "agent_conversation_interrupt",
                "agent_conversation_set_profile",
                "agent_conversation_send",
            )
        ]
        assert steps == sorted(steps)
    status = await replica.status_block()
    assert words in status
    assert "agent_conversation_set_profile" in status
    assert "wait-idle" not in status
    async with world.factory() as db:
        page = await list_work_items(
            db, user_email="user@example.com", filters=WorkItemFilters(states=("running",))
        )
    assert page.items[0].waiting is not None
    assert (page.items[0].waiting.kind, words in str(page.items[0].waiting.prompt)) == (
        "watch",
        True,
    )

    await world.limit_resets(replica)
    await world.finished()
    assert "waiting" not in (await replica.tool("agent_conversation_get"))["conversation"]
    assert words not in await replica.status_block()


@pytest.mark.asyncio
async def test_a_controller_that_ended_its_turn_hears_once_of_the_wait_and_once_of_the_end(
    world: World,
) -> None:
    replica = await world.replica("a")
    world.script = [_limited(LONG), _limited(LONG)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    row = await world.parked()
    await world.told(["paused"])
    notice = world.controller_turns[0]
    assert notice.metadata["waiting"]["turn_id"] == row.turn_id
    assert "rate limit is reached" in notice.summary
    assert "agent_conversation_set_profile" in notice.description

    # The limit is still reached when the turn is retried: no second notice.
    await world.limit_resets(replica)
    await world.parked(attempt=2)
    await world.told(["paused"])

    await world.limit_resets(replica)
    await world.finished()
    await world.told(["paused", "completed"])


@pytest.mark.asyncio
async def test_a_short_wait_stays_invisible(world: World) -> None:
    replica = await world.replica("a")
    world.script = [_limited(SHORT)]
    join = asyncio.create_task(
        replica.tool("agent_conversation_send", message="Do the work", wait=True)
    )
    await world.parked()
    await asyncio.sleep(0.5)
    assert not join.done()
    assert await world.intents() == []

    await world.limit_resets(replica)
    joined = await asyncio.wait_for(join, 20)
    assert joined["waited"] is True
    assert joined["wait_yield_reason"] is None
    await world.told([])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["agent_conversation_send", "agent_conversation_wait"])
async def test_a_joined_wait_returns_early_and_the_end_is_reported_once(
    world: World, name: str
) -> None:
    replica = await world.replica("a")
    world.script = [_limited(LONG)]
    if name == "agent_conversation_send":
        joined = await asyncio.wait_for(replica.tool(name, message="Do the work", wait=True), 10)
    else:
        world.script = [_limited(SHORT), _limited(LONG)]
        await replica.tool("agent_conversation_send", message="Do the work", wait=False)
        await world.parked()
        join = asyncio.create_task(replica.tool(name, timeout_seconds=3600))
        await asyncio.sleep(0.3)
        assert not join.done()
        await world.limit_resets(replica)
        joined = await asyncio.wait_for(join, 10)
    assert joined["wait_yield_reason"] == "worker_parked"
    assert joined["conversation"]["waiting"]["reason"] == "rate_limit"
    assert "agent_conversation_set_profile" in joined["conversation"]["recommended_action"]

    # Waiting again says the same at once, and nobody is told twice.
    again = await asyncio.wait_for(replica.tool("agent_conversation_wait"), 5)
    assert again["wait_yield_reason"] == "worker_parked"
    turn = await world.worker_turn()
    assert turn is not None and turn.status == "recoverable"
    await world.told([])

    await world.limit_resets(replica)
    await world.finished()
    await world.told(["completed"])


@pytest.mark.asyncio
async def test_a_task_step_that_waits_again_waits_until_the_turn_ends(world: World) -> None:
    replica = await world.replica("a")
    step = replica.controller_turn
    step.orchestration_mode = OrchestrationMode.TASK_PRIMARY
    step.task_id = "task-1"
    async with world.factory() as db:
        await db.execute(
            update(ManagedConversationLink).values(controller_session_id=step.session.session_id)
        )
        await db.commit()
    world.script = [_limited(LONG)]
    first = await asyncio.wait_for(
        replica.tool("agent_conversation_send", message="Do the work", wait=True), 10
    )
    assert first["wait_yield_reason"] == "worker_parked"

    # No follow-up wakes a step, so its second wait must not return at once.
    again = asyncio.create_task(replica.tool("agent_conversation_wait"))
    await asyncio.sleep(0.5)
    assert not again.done()
    await world.limit_resets(replica)
    assert (await asyncio.wait_for(again, 20))["waited"] is True


@pytest.mark.asyncio
async def test_a_notice_is_dropped_when_the_turn_went_on_first(world: World) -> None:
    replica = await world.replica("a")
    world.hold_controller = asyncio.Event()
    # The person's own question keeps the controller chat busy.
    await replica.scheduler.submit_turn(
        world.controller, "A long question", user_email="user@example.com"
    )
    world.script = [_limited(LONG)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()

    async def recorded() -> list[FollowUpIntentRow]:
        return await world.intents()

    assert len(await _eventually(recorded, "notice recorded")) == 1
    await world.limit_resets(replica)
    await world.finished()
    world.hold_controller.set()
    await world.told(["completed"])


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True])
async def test_an_unread_notice_is_replaced_when_the_turn_waits_for_something_else(
    world: World, stopped: bool
) -> None:
    replica = await world.replica("a")
    world.hold_controller = asyncio.Event()
    await replica.scheduler.submit_turn(
        world.controller, "A long question", user_email="user@example.com"
    )
    world.script = [_limited(LONG), _limited(LONG, "quota_exhausted")]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()
    if stopped:
        # The person stops the chat and with it the queued notice.
        async def queued() -> bool:
            async with world.factory() as db:
                return bool(
                    await db.scalar(
                        select(DirectTurnRequestRow.request_id).where(
                            DirectTurnRequestRow.conversation_id == world.controller,
                            DirectTurnRequestRow.status == "queued",
                        )
                    )
                )

        await _eventually(queued, "notice queued")
        await replica.scheduler.cancel_turn(world.controller)
    await world.limit_resets(replica)
    await world.parked(attempt=2)
    world.hold_controller.set()
    await world.told(["paused"])
    assert world.controller_turns[0].metadata["waiting"]["reason"] == "quota"


@pytest.mark.asyncio
async def test_a_failed_interrupt_keeps_the_completion_notification(world: World) -> None:
    replica = await world.replica("a")
    world.script = [_limited(LONG)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()
    await world.told(["paused"])
    # The controller process dies before the stop is accepted.
    with (
        patch.object(
            replica.scheduler, "cancel_turn", AsyncMock(side_effect=RuntimeError("stopped"))
        ),
        pytest.raises(RuntimeError, match="stopped"),
    ):
        await replica.tool("agent_conversation_interrupt")
    await world.limit_resets(replica)
    await world.finished()
    await world.told(["paused", "completed"])


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", [False, True])
async def test_a_restart_reports_the_wait_unless_the_tool_result_was_recorded(
    world: World, recorded: bool
) -> None:
    first = await world.replica("a")
    world.script = [_limited(LONG)]
    joined = await asyncio.wait_for(
        first.tool("agent_conversation_send", message="Do the work", wait=True), 10
    )
    assert joined["wait_yield_reason"] == "worker_parked"
    link = await world.link()
    if recorded:
        await world.transcripts.record_events(
            session_id=str(link.handoff_controller_session_id),
            events=[
                {
                    "type": "tool_result",
                    "data": {
                        "call_id": link.handoff_tool_call_id,
                        "turn_id": link.handoff_controller_turn_id,
                    },
                }
            ],
        )
    await first.scheduler.stop_direct_turn_runtime()

    second = await world.replica("b")
    await second.scheduler.recover_managed_conversation_notifications()
    await world.told([] if recorded else ["paused"])


@pytest.mark.asyncio
async def test_a_starting_replica_does_not_report_a_join_that_still_lives(world: World) -> None:
    first = await world.replica("a")
    world.hold_controller = asyncio.Event()
    await first.scheduler.submit_turn(
        world.controller, "Ask the worker", user_email="user@example.com"
    )

    async def controller_turn() -> str | None:
        async with world.factory() as db:
            return await db.scalar(
                select(DirectTurnRequestRow.turn_id).where(
                    DirectTurnRequestRow.conversation_id == world.controller,
                    DirectTurnRequestRow.status == "running",
                )
            )

    first.controller_turn.turn_id = await _eventually(controller_turn, "controller turn runs")
    world.script = [_limited(LONG)]
    await asyncio.wait_for(
        first.tool("agent_conversation_send", message="Do the work", wait=True), 10
    )
    # The tool result is still on its way into the transcript.
    second = await world.replica("b", runs_turns=False)
    await second.scheduler.recover_managed_conversation_notifications()
    assert await world.intents() == []

    # The turn ends without having recorded it: now the join is lost.
    link = await world.link()
    await first.scheduler.recover_managed_join_handoffs_for_parent(
        controller_session_id=link.handoff_controller_session_id,
        controller_turn_id=link.handoff_controller_turn_id,
    )
    world.hold_controller.set()
    await world.told(["paused"])


@pytest.mark.asyncio
async def test_a_live_join_on_another_replica_keeps_its_result(world: World) -> None:
    first = await world.replica("a")
    world.hold_controller = asyncio.Event()
    await first.scheduler.submit_turn(
        world.controller, "Ask the worker", user_email="user@example.com"
    )

    async def controller_turn() -> str | None:
        async with world.factory() as db:
            return await db.scalar(
                select(DirectTurnRequestRow.turn_id).where(
                    DirectTurnRequestRow.conversation_id == world.controller,
                    DirectTurnRequestRow.status == "running",
                )
            )

    first.controller_turn.turn_id = await _eventually(controller_turn, "controller turn runs")
    world.script = [_limited(SHORT)]
    join = asyncio.create_task(
        first.tool("agent_conversation_send", message="Do the work", wait=True)
    )
    await world.parked()
    second = await world.replica("b", runs_turns=False)
    await second.scheduler.recover_managed_conversation_notifications()
    await second.scheduler.start_follow_up_recovery(interval_seconds=0.1)
    await asyncio.sleep(0.5)
    await world.limit_resets(first)
    joined = await asyncio.wait_for(join, 20)
    assert joined["turn"]["final_content"] == "Work is done"
    assert (await world.link()).handoff_state == "pending"
    assert await world.intents() == []
    world.hold_controller.set()
    await world.told([])


@pytest.mark.asyncio
async def test_a_join_is_recovered_once_the_lease_of_its_dead_replica_ends(world: World) -> None:
    first = await world.replica("a")
    lease = await DatabaseLeaseStore(world.factory).acquire(
        conversation_lease_key(world.controller), "gone:one", ttl_seconds=4
    )
    assert lease is not None
    world.script = [_limited(SHORT)]
    join = asyncio.create_task(
        first.tool("agent_conversation_send", message="Do the work", wait=True)
    )
    await world.parked()
    join.cancel()
    await asyncio.gather(join, return_exceptions=True)
    await first.scheduler.stop_direct_turn_runtime()

    # The restart is faster than the lease of the process that died.
    second = await world.replica("b")
    await second.scheduler.recover_managed_conversation_notifications()
    assert (await world.link()).handoff_state == "pending"
    await second.scheduler.start_follow_up_recovery(interval_seconds=0.1)
    await world.limit_resets(second)
    await world.finished()
    await world.told(["completed"])


@pytest.mark.asyncio
async def test_a_join_that_lost_its_result_returns_without_it(world: World) -> None:
    first = await world.replica("a")
    world.script = [_limited(SHORT)]
    join = asyncio.create_task(
        first.tool("agent_conversation_send", message="Do the work", wait=True)
    )
    await world.parked()
    # No lease protects this join: its replica looked dead to the one that starts.
    second = await world.replica("b", runs_turns=False)
    await second.scheduler.recover_managed_conversation_notifications()
    assert (await world.link()).handoff_state == "fallback_claimed"
    await world.limit_resets(first)
    joined = await asyncio.wait_for(join, 20)
    assert joined["fallback_owned"] is True
    assert "Work is done" not in json.dumps(joined)
    await world.told(["completed"])


@pytest.mark.asyncio
async def test_a_joined_retry_returns_early(world: World) -> None:
    replica = await world.replica("a")
    world.script = [StepOutput(summary="Broken", error="Broken"), _limited(LONG)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)

    async def failed() -> bool:
        return (await world.link()).turn_state == "failed"

    await _eventually(failed, "worker failed")
    await world.released(replica)
    replica.loop.providers.guardrails.read_events = AsyncMock(
        return_value=EventReadResult(
            events=[{"seq": 1, "type": "user_message", "data": {"content": "Do the work"}}],
            last_seq=1,
            has_more=False,
        )
    )
    joined = await asyncio.wait_for(replica.tool("agent_conversation_retry", wait=True), 10)
    assert joined.get("wait_yield_reason") == "worker_parked", joined
    assert joined["conversation"]["waiting"]["reason"] == "rate_limit"


@pytest.mark.asyncio
async def test_parked_work_continues_on_another_profile(world: World) -> None:
    replica = await world.replica("a")
    world.script = [_limited(LONG)]
    await replica.tool("agent_conversation_send", message="Do the work", wait=False)
    parked = await world.parked()
    await world.told(["paused"])

    interrupted = await replica.tool("agent_conversation_interrupt")
    assert interrupted["status"] == "interrupted"
    changed = await replica.tool(
        "agent_conversation_set_profile", agent_profile_id="senior", reason="Its limit is reached"
    )
    assert changed["current_profile_id"] == "senior"
    sent = await asyncio.wait_for(
        replica.tool("agent_conversation_send", message="Continue", wait=True), 20
    )
    assert sent["waited"] is True
    assert "waiting" not in sent["conversation"]
    await world.finished()
    async with world.factory() as db:
        old = await db.get(DirectTurnRequestRow, parked.admission_order)
        assert old is not None and old.status == "cancelled"
    assert world.worker_attempts == 2
    await world.told(["paused"])


@pytest.mark.asyncio
async def test_another_replica_answers_and_its_joined_wait_returns(world: World) -> None:
    runner = await world.replica("a")
    other = await world.replica("b", runs_turns=False)
    world.script = [_limited(SHORT), _limited(LONG)]
    await runner.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()
    join = asyncio.create_task(other.tool("agent_conversation_wait", timeout_seconds=3600))
    await asyncio.sleep(0.3)
    await world.limit_resets(runner)
    joined = await asyncio.wait_for(join, 10)
    assert joined["wait_yield_reason"] == "worker_parked"

    got = (await other.tool("agent_conversation_get"))["conversation"]
    assert got["waiting"]["reason"] == "rate_limit"
    assert "rate limit is reached" in await other.status_block()
    await world.limit_resets(runner)
    await world.finished()
    assert "waiting" not in (await other.tool("agent_conversation_get"))["conversation"]
    await world.told(["completed"])


@pytest.mark.asyncio
async def test_a_join_that_reads_a_long_wait_late_still_reports_it(world: World) -> None:
    runner = await world.replica("a")
    other = await world.replica("b", runs_turns=False)
    world.script = [_limited(SHORT), _limited(BARELY_LONG)]
    await runner.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()
    join = asyncio.create_task(other.tool("agent_conversation_wait", timeout_seconds=3600))
    await asyncio.sleep(0.3)
    await world.limit_resets(runner)
    joined = await asyncio.wait_for(join, 10)
    assert joined["wait_yield_reason"] == "worker_parked"
    # The wait itself told the controller, so no notice does.
    await world.told([])

    await world.limit_resets(runner)
    await world.finished()
    await world.told(["completed"])


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [LONG, BARELY_LONG])
async def test_a_restart_keeps_the_wait_and_reports_a_lost_join(
    world: World, seconds: float
) -> None:
    first = await world.replica("a")
    world.script = [_limited(SHORT), _limited(seconds)]
    await first.tool("agent_conversation_send", message="Do the work", wait=False)
    await world.parked()
    join = asyncio.create_task(first.tool("agent_conversation_wait", timeout_seconds=3600))

    async def joined() -> bool:
        return (await world.link()).handoff_state == "pending"

    await _eventually(joined, "join recorded")
    # The controller process dies in the wait; the turn is then parked for long.
    join.cancel()
    await asyncio.gather(join, return_exceptions=True)
    await world.limit_resets(first)
    await world.parked(attempt=2)
    await first.scheduler.stop_direct_turn_runtime()
    await world.told([])

    second = await world.replica("b")
    await second.scheduler.recover_managed_conversation_notifications()
    await second.scheduler.recover_follow_up_intents()
    got = (await second.tool("agent_conversation_get"))["conversation"]
    assert got["waiting"]["reason"] == "rate_limit"
    await world.told(["paused"])

    await world.limit_resets(second)
    await world.finished()
    await world.told(["paused", "completed"])
