"""Failed background work reaches its agent first, and the person only when needed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from cognis.core.agent_direct import agent_direct_context_ref
from cognis.core.agent_loop import PauseWaiter
from cognis.core.events import EventBus, EventType
from cognis.core.failure_fixes import request_failure_fix
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.session import SessionManager
from cognis.core.web_push import WebPushRuntimeConfig, WebPushService
from cognis.core.work_items import WorkItemFilters, list_work_items
from cognis.core.workflow_engine import WorkflowEngine
from cognis.models.session import EventAppendResult
from cognis.models.task import TaskModel
from cognis.models.workflow import CompletionDeliveryPolicy
from cognis.store.database import create_engine, create_session_factory
from cognis.store.direct_turns import DirectTurnPayloadV1, DirectTurnStore
from cognis.store.models import Base, Conversation, FollowUpIntentRow, Schedule
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_schedule,
    create_task,
    create_user,
)

OWNER = "owner@example.com"
AGENT = "agent-1"


@pytest.fixture
async def runtime(tmp_path: Any) -> Any:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'failures.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as session:
        await create_user(session, email=OWNER, name="Owner", password_hash="x", role="user")
        await create_agent(
            session, agent_id=AGENT, owner_email=OWNER, name="Atlas", status="active"
        )
        await create_schedule(
            session,
            schedule_id="schedule-1",
            name="Journal",
            schedule_type="interval",
            interval_seconds=1800,
            agent_id=AGENT,
            task_template={"title": "Journal"},
            next_fire_at=datetime.now(UTC) + timedelta(hours=1),
            created_by=OWNER,
        )
        await session.commit()
    bus = EventBus()
    events: list[Any] = []

    async def capture(event: Any) -> None:
        events.append(event)

    async def persist_intent(event: Any) -> None:
        # What the turn scheduler does on admission: the requested turn becomes
        # a durable intent.
        if event.type != EventType.FOLLOW_UP_TURN_REQUESTED:
            return
        async with factory() as session:
            session.add(
                FollowUpIntentRow(
                    intent_id=f"fui_{len(events)}",
                    conversation_id=event.data["conversation_id"],
                    follow_up_id=event.data["follow_up"]["follow_up_id"],
                    event_payload=dict(event.data),
                    status="pending",
                    attempt_count=0,
                )
            )
            await session.commit()

    bus.subscribe_all(capture)
    bus.subscribe_all(persist_intent)
    providers = SimpleNamespace(
        guardrails=SimpleNamespace(
            create_session=AsyncMock(),
            record_events=AsyncMock(
                return_value=EventAppendResult(ok=True, count=1, first_seq=1, last_seq=1)
            ),
        )
    )
    workflow = WorkflowEngine(
        session_factory=factory,
        providers=providers,
        agent_loop=SimpleNamespace(),  # type: ignore[arg-type]
        step_evaluator=SimpleNamespace(),  # type: ignore[arg-type]
        workflow_registry=SimpleNamespace(),  # type: ignore[arg-type]
        session_manager=SessionManager(factory, providers, SimpleNamespace(), bus),
        event_bus=bus,
        pause_waiter=PauseWaiter(),
    )
    push = WebPushService(
        session_factory=factory,
        event_bus=bus,
        config=WebPushRuntimeConfig(
            enabled=False, public_key="", private_key="", subject="mailto:owner@example.com"
        ),
    )
    pushes: list[dict[str, Any]] = []

    async def _sent() -> dict[str, int]:
        return {}

    def send_to_user(**payload: Any) -> Any:
        pushes.append(payload)
        return _sent()

    push.send_to_user = send_to_user  # type: ignore[method-assign]
    try:
        yield SimpleNamespace(factory=factory, workflow=workflow, events=events, pushes=pushes)
    finally:
        await engine.dispose()


async def _web_chat(runtime: Any) -> str:
    async with runtime.factory() as session:
        chat = await create_conversation(
            session, OWNER, AGENT, "web", context_data={"kind": "agent_direct"}
        )
        await session.commit()
    return str(chat.conversation_id)


async def _task(
    runtime: Any,
    *,
    mode: str,
    status: str = "failed",
    scheduled: bool = False,
    created_at: datetime | None = None,
) -> TaskModel:
    async with runtime.factory() as session:
        row = await create_task(
            session,
            created_by=OWNER,
            agent_id=AGENT,
            title="Journal",
            status=status,
            source_type="scheduler" if scheduled else "api",
            source_ref="schedule-1" if scheduled else None,
            completion_mode_family=mode,
        )
        row.result_summary = "Upstream returned 502"
        row.completed_at = datetime.now(UTC)
        if created_at is not None:
            row.created_at = created_at
        await session.commit()
    return TaskModel(
        task_id=row.task_id,
        title=row.title,
        created_by=OWNER,
        agent_id=AGENT,
        status=status,
        source_type=row.source_type,
        source_ref=row.source_ref,
        result_summary=row.result_summary,
        created_at=row.created_at,
        completion_delivery=CompletionDeliveryPolicy(completion_mode_family=mode),
    )


def _turns(runtime: Any) -> list[Any]:
    return [e for e in runtime.events if e.type == EventType.FOLLOW_UP_TURN_REQUESTED]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "default"])
async def test_a_failed_task_goes_to_its_agent_without_a_push(runtime: Any, mode: str) -> None:
    chat = await _web_chat(runtime)
    task = await _task(runtime, mode=mode)

    await runtime.workflow.deliver_task_outcome(task)

    (turn,) = _turns(runtime)
    assert turn.data["conversation_id"] == chat
    assert turn.data["follow_up"]["status"] == "failed"
    (failed,) = [e for e in runtime.events if e.type == EventType.TASK_FAILED]
    assert failed.data["agent_handled"] is True
    assert runtime.pushes == []


@pytest.mark.asyncio
async def test_a_direct_failure_notifies_the_person(runtime: Any) -> None:
    await _web_chat(runtime)
    task = await _task(runtime, mode="direct")

    await runtime.workflow.deliver_task_outcome(task)

    assert _turns(runtime) == []
    (push,) = runtime.pushes
    assert push["user_email"] == OWNER
    assert push["body"].startswith("Task failed: Journal")


@pytest.mark.asyncio
async def test_a_failure_without_a_result_conversation_goes_to_the_agents_main_chat(
    runtime: Any,
) -> None:
    task = await _task(runtime, mode="auto")

    await runtime.workflow.deliver_task_outcome(task)

    (turn,) = _turns(runtime)
    async with runtime.factory() as session:
        main = await session.scalar(
            select(Conversation).where(
                Conversation.context_ref == agent_direct_context_ref(OWNER, AGENT)
            )
        )
    assert main is not None
    assert turn.data["conversation_id"] == main.conversation_id
    assert runtime.pushes == []


@pytest.mark.asyncio
async def test_one_agent_turn_per_schedule_incident(runtime: Any) -> None:
    await _web_chat(runtime)
    start = datetime.now(UTC) - timedelta(hours=3)

    async def fire(status: str, minutes: int) -> TaskModel:
        return await _task(
            runtime,
            mode="auto",
            status=status,
            scheduled=True,
            created_at=start + timedelta(minutes=minutes),
        )

    async def deliver(task: TaskModel) -> int:
        await runtime.workflow.deliver_task_outcome(task)
        return len([t for t in _turns(runtime) if t.data["follow_up"]["status"] == "failed"])

    async def settle(task: TaskModel) -> None:
        # What the schedule does with a delivered outcome: count a failure,
        # reset the streak on success.
        async with runtime.factory() as session:
            schedule = await session.get(Schedule, "schedule-1")
            schedule.last_terminal_task_id = task.task_id
            schedule.consecutive_errors = (
                0 if task.status == "completed" else schedule.consecutive_errors + 1
            )
            await session.commit()

    # Two fires fail at once; the later one is delivered and counted first.
    earlier, later = await fire("failed", 0), await fire("failed", 30)
    turns = [await deliver(later)]
    await settle(later)
    turns.append(await deliver(earlier))
    await settle(earlier)
    third = await fire("failed", 60)
    turns.append(await deliver(third))
    await settle(third)
    # A success ends the incident; the next failure opens a new one.
    success = await fire("completed", 90)
    await deliver(success)
    await settle(success)
    fourth = await fire("failed", 120)
    turns.append(await deliver(fourth))

    assert turns == [1, 1, 1, 2]
    # The success's own result notice is the only thing the person gets.
    assert ["failed" in push["body"] for push in runtime.pushes] == [False]
    failed = [e for e in runtime.events if e.type == EventType.TASK_FAILED]
    assert len(failed) == 4  # Every failure still settles its schedule.


@pytest.mark.asyncio
async def test_a_failure_is_not_skipped_for_a_turn_the_agent_never_got(runtime: Any) -> None:
    # The streak is open, but the agent's turn for it failed (or was never
    # recorded): the next failure goes to the agent again instead of nowhere.
    await _web_chat(runtime)
    async with runtime.factory() as session:
        schedule = await session.get(Schedule, "schedule-1")
        schedule.consecutive_errors = 1
        await session.commit()
    first = await _task(runtime, mode="auto", scheduled=True)

    await runtime.workflow.deliver_task_outcome(first)
    async with runtime.factory() as session:
        intent = await session.scalar(select(FollowUpIntentRow))
        assert intent is not None
        intent.status = "failed"
        await session.commit()
    second = await _task(runtime, mode="auto", scheduled=True)
    await runtime.workflow.deliver_task_outcome(second)

    assert [t.data["follow_up"]["task_id"] for t in _turns(runtime)] == [
        first.task_id,
        second.task_id,
    ]
    assert runtime.pushes == []


@pytest.mark.asyncio
async def test_a_silent_task_failure_still_reaches_its_agent(runtime: Any) -> None:
    await _web_chat(runtime)
    task = await _task(runtime, mode="auto")
    task.delivery.mode = "silent"

    await runtime.workflow.deliver_task_outcome(task)

    (turn,) = _turns(runtime)
    assert turn.data["follow_up"]["status"] == "failed"
    assert runtime.pushes == []


@pytest.mark.asyncio
async def test_a_failure_the_agent_is_on_shows_in_work_not_needs_you(runtime: Any) -> None:
    await _web_chat(runtime)
    task = await _task(runtime, mode="auto")
    await runtime.workflow.deliver_task_outcome(task)
    async with runtime.factory() as session:
        intent = await session.scalar(select(FollowUpIntentRow))
        assert intent is not None

        async def item() -> Any:
            page = await list_work_items(session, user_email=OWNER, filters=WorkItemFilters())
            return next(i for i in page.items if i.id == f"task:{task.task_id}")

        # The follow-up waits for its turn: the agent is on it.
        on_it = await item()
        intent.status = "failed"
        await session.flush()
        # The agent could not get to it: it is the person's again.
        unhandled = await item()

    assert (on_it.state, on_it.agent_on_it) == ("failed", True)
    assert (unhandled.state, unhandled.agent_on_it) == ("failed", False)


class _Admission:
    """The durable admission a person's message gets, without running a turn."""

    def __init__(self, factory: Any) -> None:
        self.store = DirectTurnStore(factory)
        self.messages: list[tuple[str, str]] = []

    async def submit_turn(self, conversation_id: str, content: str, **kwargs: Any) -> None:
        self.messages.append((conversation_id, content))
        await self.store.admit(
            conversation_id=conversation_id,
            session_id=None,
            agent_id=AGENT,
            user_id=kwargs["user_email"],
            idempotency_scope=kwargs["idempotency_scope"],
            idempotency_key=kwargs["idempotency_key"],
            payload=DirectTurnPayloadV1(content=content).model_dump(mode="json"),
        )


@pytest.mark.asyncio
async def test_asking_the_agent_to_fix_a_failure_reaches_the_incident_conversation_once(
    runtime: Any,
) -> None:
    incident = await _web_chat(runtime)
    task = await _task(runtime, mode="auto", scheduled=True)
    await runtime.workflow.deliver_task_outcome(task)
    admission = _Admission(runtime.factory)

    async def main_chat(user_email: str, agent_id: str) -> str:
        raise AssertionError("the incident conversation exists; no main chat is created")

    async def ask(user: str = OWNER) -> Any:
        return await request_failure_fix(
            runtime.factory,
            admission,  # type: ignore[arg-type]
            user_email=user,
            task_id=task.task_id,
            body="Tohle nefunguje, oprav to prosím.",
            main_chat=main_chat,
        )

    with pytest.raises(FeedbackError) as other:
        await ask("mallory@example.com")
    assert other.value.status == 404
    first, again = await ask(), await ask()

    assert (first.agent_name, first.conversation_id, first.state) == ("Atlas", incident, "working")
    assert again.state == "working"
    ((conversation_id, message),) = admission.messages
    assert conversation_id == incident
    assert message.startswith("Tohle nefunguje, oprav to prosím.")
    assert "schedule-1" in message and task.task_id in message
