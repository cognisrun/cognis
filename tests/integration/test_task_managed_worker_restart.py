"""A task keeps the managed worker it waits for when its controller restarts."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from cognis.core.agent_loop import OrchestrationMode, _append_tool_call_event
from cognis.core.untrusted_content import unwrap_untrusted_tool_output
from cognis.models.tool import ToolCall
from cognis.store import queries
from cognis.store.models import DirectTurnRequestRow, ManagedConversationLink, Session, Task
from cognis.tools.builtin.orchestration import (
    AGENT_CONVERSATION_CREATE_TOOL,
    AGENT_CONVERSATION_WAIT_TOOL,
)
from cognis.tools.registry import RegisteredTool
from tests.integration.test_task_delegation_recovery import (  # noqa: F401
    _AdmissionLedger,
    _claim,
    _Executor,
    _expire,
    _results,
    _run_step_controller,
    _run_step_ctx,
    _seed,
    database,
)

pytestmark = pytest.mark.integration


def _turn_row(turn_id, conversation_id, session_id):
    return DirectTurnRequestRow(
        turn_id=turn_id,
        conversation_id=conversation_id,
        session_id=session_id,
        agent_id="primary",
        user_id="user@example.com",
        idempotency_scope="managed",
        idempotency_key=turn_id,
        admission_hash="hash",
        payload_hash="hash",
        payload={},
        status="running",
    )


async def _start_worker(database, ids):  # noqa: F811
    """A worker conversation with one admitted, running turn, created by the step."""
    _, session_id, _, _, conversation_id = ids
    worker, worker_session, worker_turn = (uuid4().hex for _ in range(3))
    async with database() as db:
        await queries.create_conversation(
            db,
            user_email="user@example.com",
            agent_id="primary",
            context_type="agent_work",
            conversation_id=worker,
        )
        await db.flush()
        db.add(
            Session(
                session_id=worker_session,
                intaris_session_id=worker_session,
                conversation_id=worker,
                user_email="user@example.com",
                agent_id="primary",
            )
        )
        db.add(_turn_row(worker_turn, worker, worker_session))
        link = await queries.create_managed_conversation_link(
            db,
            user_email="user@example.com",
            controller_agent_id="primary",
            controller_conversation_id=conversation_id,
            controller_session_id=session_id,
            target_agent_id="primary",
            target_conversation_id=worker,
            target_session_id=worker_session,
            title="Worker",
            turn_state="running",
            active_turn_id=worker_turn,
            notify_on_completion=False,
        )
        await db.commit()
        return SimpleNamespace(
            link_id=link.link_id,
            conversation_id=worker,
            session_id=worker_session,
            turn_id=worker_turn,
        )


async def _record_call(ledger, fence, ids, call):
    _, session_id, _, turn_id, _ = ids
    events = []
    _append_tool_call_event(events, call)
    events[0].data["turn_id"] = turn_id
    await ledger.record_events(session_id, events)
    await fence.record_tool_dispatch(
        session_id=session_id,
        turn_id=turn_id,
        descriptors=[
            {"call_id": call.call_id, "tool_name": call.name, "dispatch_state": "pending"}
        ],
    )


async def _interrupted_create(database, ids, ledger, worker):  # noqa: F811
    """State a stopped controller leaves while ``agent_conversation_create`` waits."""
    task_id, session_id, call_id, turn_id, _ = ids
    fence = await _claim(database, task_id, "controller-one")
    call = ToolCall(
        call_id=call_id,
        name="agent_conversation_create",
        arguments={"agent_id": "primary", "title": "Worker", "initial_message": "Write it."},
    )
    await _record_call(ledger, fence, ids, call)
    async with database() as db:
        assert await queries.begin_managed_conversation_join_handoff(
            db,
            worker.link_id,
            target_turn_id=worker.turn_id,
            controller_session_id=session_id,
            controller_turn_id=turn_id,
            tool_call_id=call_id,
        )
        await db.commit()


async def _wait_for_worker(database, ids, ledger, worker, *, owner):  # noqa: F811
    """Start the step's ``agent_conversation_wait`` and return it while it waits."""
    task_id, _, call_id, _, _ = ids
    executor = _Executor([], instance="instance")
    loop = _run_step_controller(database, ledger, executor)
    loop._turn_scheduler = SimpleNamespace(cancel_turn=AsyncMock())
    fence = await _claim(database, task_id, owner)
    ctx = _step_context(ids, fence, executor)
    call = ToolCall(
        call_id=call_id,
        name="agent_conversation_wait",
        arguments={"conversation_id": worker.conversation_id},
    )
    await _record_call(ledger, fence, ids, call)
    waiting = asyncio.create_task(
        loop._handle_orchestration_tool(call, ctx=ctx, events_to_record=[])
    )
    for _ in range(200):
        async with database() as db:
            link = await queries.get_managed_conversation_link(db, worker.link_id)
        if link.handoff_state == "pending":
            break
        assert not waiting.done(), waiting.result()
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    assert waiting.done() is False
    return loop, fence, waiting


def _step_context(ids, fence, executor):
    ctx = _run_step_ctx(ids, fence, executor)
    ctx.orchestration_mode = OrchestrationMode.TASK_PRIMARY
    for tool in (AGENT_CONVERSATION_CREATE_TOOL, AGENT_CONVERSATION_WAIT_TOOL):
        ctx.tool_registry.register(RegisteredTool(definition=tool))
    return ctx


async def _finish_worker(database, worker):  # noqa: F811
    async with database() as db:
        assert await queries.settle_managed_conversation_link(
            db,
            worker.link_id,
            expected_active_turn_id=worker.turn_id,
            conversation_state="completed",
            turn_state="completed",
            target_session_id=worker.session_id,
            last_result_summary="The report is ready.",
            last_error=None,
            clear_active_turn_id=True,
            clear_notify_on_completion=False,
            completed=True,
        )
        await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["agent_conversation_create", "agent_conversation_wait"])
@pytest.mark.parametrize("claimed_by_a_starting_controller", [False, True])
@pytest.mark.parametrize("worker_finishes", ["before the task resumes", "after it"])
async def test_a_task_gets_its_workers_result_after_a_controller_restart(
    database,  # noqa: F811
    worker_finishes,
    claimed_by_a_starting_controller,
    tool,
):
    ids = await _seed(database)
    task_id, session_id, call_id, turn_id, _ = ids
    ledger = _AdmissionLedger()
    worker = await _start_worker(database, ids)
    if tool == "agent_conversation_create":
        await _interrupted_create(database, ids, ledger, worker)
    else:
        first, fence, waiting = await _wait_for_worker(
            database, ids, ledger, worker, owner="controller-one"
        )
        # The queue stops: it signals the run, then cancels it.
        fence.cancel_event.set()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        first._turn_scheduler.cancel_turn.assert_not_awaited()

    if claimed_by_a_starting_controller:
        async with database() as db:
            assert await queries.claim_managed_conversation_join_handoff(
                db,
                worker.link_id,
                target_turn_id=worker.turn_id,
                controller_session_id=session_id,
                controller_turn_id=turn_id,
                tool_call_id=call_id,
            )
            await db.commit()
    if worker_finishes == "before the task resumes":
        await _finish_worker(database, worker)

    await _expire(database)
    executor = _Executor([], instance="instance")
    fence = await _claim(database, task_id, "controller-two")
    second = _run_step_controller(database, ledger, executor)
    second._turn_scheduler = SimpleNamespace(cancel_turn=AsyncMock())
    resumed = asyncio.create_task(second.run_step(_step_context(ids, fence, executor)))
    if worker_finishes == "after it":
        await asyncio.sleep(0.3)
        # The step waits for the same worker instead of going on without it.
        assert resumed.done() is False
        assert _results(ledger, session_id, call_id) == []
        await _finish_worker(database, worker)

    output = await asyncio.wait_for(resumed, timeout=20)

    assert output is not None and output.summary == "Recovered"
    (result,) = _results(ledger, session_id, call_id)
    assert result["is_error"] is False, result["output"]
    assert "The report is ready." in unwrap_untrusted_tool_output(result["output"])
    assert await fence.recovery_batches() == {}
    second._turn_scheduler.cancel_turn.assert_not_awaited()
    async with database() as db:
        # The worker is free for the task's next message, and reports once only.
        link = await queries.get_managed_conversation_link(db, worker.link_id)
        assert (link.handoff_state, link.notify_on_completion) == ("acknowledged", False)


async def _resume_after_restart(database, ids, ledger, worker):  # noqa: F811
    """Controller two resumes the task and waits for the worker again."""
    await _interrupted_create(database, ids, ledger, worker)
    await _expire(database)
    executor = _Executor([], instance="instance")
    fence = await _claim(database, ids[0], "controller-two")
    loop = _run_step_controller(database, ledger, executor)
    loop._turn_scheduler = SimpleNamespace(cancel_turn=AsyncMock())
    handle, loop.rejoining = loop._handle_orchestration_tool, asyncio.Event()

    async def observed(*args, **kwargs):
        loop.rejoining.set()
        return await handle(*args, **kwargs)

    loop._handle_orchestration_tool = observed
    return loop, loop.run_step(_step_context(ids, fence, executor))


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up_delivered", [False, True])
async def test_a_late_first_controller_never_makes_the_result_arrive_twice(
    database,  # noqa: F811
    follow_up_delivered,
):
    """It lost its lease, unwinds late and claims the follow-up under the new wait."""
    ids = await _seed(database)
    _, session_id, call_id, turn_id, _ = ids
    ledger = _AdmissionLedger()
    worker = await _start_worker(database, ids)
    loop, step = await _resume_after_restart(database, ids, ledger, worker)
    resumed = asyncio.create_task(step)
    await asyncio.wait_for(loop.rejoining.wait(), timeout=20)
    await asyncio.sleep(0.5)
    async with database() as db:
        assert await queries.claim_managed_conversation_join_handoff(
            db,
            worker.link_id,
            target_turn_id=worker.turn_id,
            controller_session_id=session_id,
            controller_turn_id=turn_id,
            tool_call_id=call_id,
        )
        if follow_up_delivered:
            link = await db.get(ManagedConversationLink, worker.link_id)
            link.notify_on_completion = False
        await db.commit()
    await _finish_worker(database, worker)

    try:
        async with asyncio.timeout(20):
            while not _results(ledger, session_id, call_id):
                await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
    finally:
        resumed.cancel()
        await asyncio.gather(resumed, return_exceptions=True)
    (result,) = _results(ledger, session_id, call_id)
    in_call = "The report is ready." in result["output"]
    async with database() as db:
        link = await queries.get_managed_conversation_link(db, worker.link_id)
    assert in_call is not follow_up_delivered
    # Whatever the call reports is not announced a second time.
    assert link.notify_on_completion is False


@pytest.mark.asyncio
async def test_a_worker_that_continued_in_a_new_turn_is_still_joined(database):  # noqa: F811
    """The continuation starts between reading the join and taking it over."""
    ids = await _seed(database)
    _, session_id, call_id, _, _ = ids
    ledger = _AdmissionLedger()
    worker = await _start_worker(database, ids)
    loop, step = await _resume_after_restart(database, ids, ledger, worker)
    handle, successor = loop._handle_orchestration_tool, uuid4().hex

    async def continue_first(tc, **kwargs):
        loop._handle_orchestration_tool = handle
        async with database() as db:
            db.add(_turn_row(successor, worker.conversation_id, worker.session_id))
            await db.flush()
            assert await queries.advance_managed_conversation_continuation(
                db,
                worker.conversation_id,
                predecessor_turn_id=worker.turn_id,
                successor_turn_id=successor,
                reason="output_limit",
            )
            await db.commit()
        return await handle(tc, **kwargs)

    loop._handle_orchestration_tool = continue_first
    resumed = asyncio.create_task(step)
    await asyncio.wait_for(loop.rejoining.wait(), timeout=20)
    await asyncio.sleep(0.5)
    assert _results(ledger, session_id, call_id) == []
    worker.turn_id = successor
    await _finish_worker(database, worker)
    await asyncio.wait_for(resumed, timeout=20)

    (result,) = _results(ledger, session_id, call_id)
    assert result["is_error"] is False
    assert "The report is ready." in result["output"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["cancelled", "revised", "step timeout"])
async def test_other_interruptions_of_a_task_still_stop_its_worker(database, reason):  # noqa: F811
    ids = await _seed(database)
    worker = await _start_worker(database, ids)
    loop, fence, waiting = await _wait_for_worker(
        database, ids, _AdmissionLedger(), worker, owner="controller-one"
    )
    async with database() as db:
        task = await db.get(Task, ids[0])
        if reason == "cancelled":
            task.status = "cancelled"
        elif reason == "revised":
            task.attempt_number += 1
        await db.commit()
    if reason != "step timeout":
        fence.cancel_event.set()

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    loop._turn_scheduler.cancel_turn.assert_awaited_once_with(worker.conversation_id)


@pytest.mark.asyncio
async def test_a_worker_that_was_never_admitted_is_not_waited_for(database):  # noqa: F811
    """The controller stopped between creating the conversation and its first turn."""
    from sqlalchemy import delete

    ids = await _seed(database)
    task_id, session_id, call_id, _, _ = ids
    ledger = _AdmissionLedger()
    worker = await _start_worker(database, ids)
    await _interrupted_create(database, ids, ledger, worker)
    async with database() as db:
        await db.execute(delete(DirectTurnRequestRow))
        await db.commit()

    await _expire(database)
    executor = _Executor([], instance="instance")
    fence = await _claim(database, task_id, "controller-two")
    second = _run_step_controller(database, ledger, executor)
    second._turn_scheduler = SimpleNamespace(cancel_turn=AsyncMock())
    resumed = asyncio.create_task(second.run_step(_step_context(ids, fence, executor)))
    try:
        async with asyncio.timeout(20):
            while not _results(ledger, session_id, call_id):
                await asyncio.sleep(0.05)
    finally:
        # The step itself stays open while the worker's link does.
        resumed.cancel()
        await asyncio.gather(resumed, return_exceptions=True)

    (result,) = _results(ledger, session_id, call_id)
    assert result["uncertain"] is True
