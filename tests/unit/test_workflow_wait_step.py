"""Workflow ``wait`` steps: pause without an agent, settle exactly once, survive restarts.

Contract: docs/specs/work-board-v2.md §5 and §7. Runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL, where two controller replicas share
one database.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import schema, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from cognis import json_codec as json
from cognis.core.agent_loop import AgentLoop
from cognis.core.events import EventBus
from cognis.core.invariants.workflow_waits import WorkflowWaitTimeouts
from cognis.core.task_execution import (
    TaskExecutionFence,
    TaskExecutionStore,
    bind_task_execution_fence,
    reset_task_execution_fence,
)
from cognis.core.task_queue import TaskQueue, _row_to_task_model
from cognis.core.work_items import get_work_item
from cognis.core.workflow_waits import (
    WaitResumeError,
    expired_waits,
    resume_from_workflow,
    wait_timestamp,
)
from cognis.models.task import TaskStatus
from cognis.models.tool import ToolCall
from cognis.models.workflow import StepDefinition, Workflow, canonical_workflow_digest
from cognis.store.models import StepRun, User
from cognis.store.models import Task as TaskRow
from tests.unit.test_workflow_deterministic_execution import _engine_runtime

OWNER = "user@example.com"


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def database(request, tmp_path):
    admin = None
    if request.param == "sqlite":
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/wait.db")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = make_url(url).set(drivername="postgresql+asyncpg")
        name = f"wait_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(schema.CreateSchema(name))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": name}})
    try:
        yield engine
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(schema.DropSchema(name, cascade=True))
            await admin.dispose()


def _workflow(*, on_error: str | None = None, on_timeout: str = "fail") -> Workflow:
    return Workflow(
        workflow_id="wf-watch",
        name="Fix and ship",
        steps=[
            StepDefinition(
                name="await_review",
                type="wait",
                wait={
                    "key": "await_review",
                    "until_text": "PR approved and CI green",
                    "timeout_seconds": 3600,
                    "on_timeout": on_timeout,
                },
                on_error=on_error,
                stage={"id": "await_review", "label": "Review and CI", "kind": "watch"},
            ),
            StepDefinition(
                name="report",
                type="complete",
                complete={"summary": "Shipped"},
                stage={"id": "report", "label": "Report", "kind": "communication"},
            ),
        ],
    )


class _Replica:
    """One controller replica: its own task-execution owner and queue."""

    def __init__(self, factory: Any) -> None:
        self.store = TaskExecutionStore(
            factory,
            owner_id=f"replica-{uuid.uuid4().hex[:8]}",
            max_active_global=2,
            max_active_per_agent=2,
        )
        self.queue = TaskQueue(
            session_factory=factory,
            # A watch has no in-memory waiter: it is never a pending interaction.
            workflow_engine=SimpleNamespace(
                _pause_waiter=SimpleNamespace(find_pending=lambda **_: None)
            ),
            workflow_registry=SimpleNamespace(),
            event_bus=EventBus(),
        )

    async def run(self, rt: SimpleNamespace, claim: Any, workflow: Workflow) -> Any:
        async with rt.factory() as db:
            task = _row_to_task_model(await db.get(TaskRow, claim.task_id))
        fence = TaskExecutionFence(self.store, claim, asyncio.Event())
        token = bind_task_execution_fence(fence)
        try:
            return await rt.engine.execute_workflow(task, workflow)
        finally:
            reset_task_execution_fence(token)
            await fence.close()


async def _runtime(tmp_path: Any, engine: Any) -> SimpleNamespace:
    db_engine, factory, workflow_engine, task, _bus = await _engine_runtime(
        tmp_path, database_engine=engine
    )
    # A wait never runs an agent turn.
    workflow_engine._agent_loop.run_step = AsyncMock(side_effect=AssertionError("agent turn"))
    return SimpleNamespace(factory=factory, engine=workflow_engine, task_id=task.task_id)


async def _row(rt: SimpleNamespace) -> TaskRow:
    async with rt.factory() as db:
        row = await db.get(TaskRow, rt.task_id)
        assert row is not None
        return row


async def _wait_runs(rt: SimpleNamespace) -> list[StepRun]:
    async with rt.factory() as db:
        return list(
            await db.scalars(
                select(StepRun)
                .where(StepRun.step_name == "await_review")
                .order_by(StepRun.started_at)
            )
        )


async def _open_wait(rt: SimpleNamespace, replica: _Replica, workflow: Workflow) -> dict:
    claim = await replica.store.claim_existing(rt.task_id, statuses={"running"})
    paused = await replica.run(rt, claim, workflow)
    assert paused.status == TaskStatus.PAUSED
    row = await _row(rt)
    assert row.status == "paused"
    assert row.workflow_state["pending_pause_type"] == "watch"
    return row.workflow_state["pending_pause_payload"]


@pytest.mark.asyncio
async def test_met_resumes_once_across_replicas_and_continues(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    a, b = _Replica(rt.factory), _Replica(rt.factory)
    workflow = _workflow()
    pause = await _open_wait(rt, a, workflow)
    assert (pause["key"], pause["generation"], pause["until_text"]) == (
        "await_review",
        1,
        "PR approved and CI green",
    )
    # Paused tasks are not claimable: nothing runs while it waits.
    assert await b.store.claim_ready() is None

    evidence = [{"label": "PR #12", "url": "https://git.example.org/pr/12"}]
    from cognis.core.workflow_waits import WaitEvidence

    results = await asyncio.gather(
        *(
            replica.queue.resume_wait(
                rt.task_id,
                key="await_review",
                generation=1,
                outcome="met",
                evidence=[WaitEvidence(**item) for item in evidence],
                resolved_by="user:test",
            )
            for replica in (a, b, a, b)
        )
    )
    assert sorted(result.resumed for result in results) == [False, False, False, True]
    assert (await _row(rt)).status == "ready"

    claim = await b.store.claim_ready()
    assert claim is not None and claim.task_id == rt.task_id
    assert await a.store.claim_ready() is None
    done = await b.run(rt, claim, workflow)
    assert done.status == TaskStatus.COMPLETED
    outputs = done.workflow_state.step_outputs["await_review"]["outputs"]
    assert (outputs["outcome"], outputs["evidence"]) == ("met", evidence)
    runs = await _wait_runs(rt)
    assert [run.status for run in runs] == ["approved"]

    # The same resume again is a no-op; another generation or outcome is refused.
    again = await a.queue.resume_wait(
        rt.task_id, key="await_review", generation=1, outcome="met", resolved_by="user:test"
    )
    assert again.resumed is False
    for kwargs, code in (
        ({"generation": 2, "outcome": "met"}, "stale_wait"),
        ({"generation": 1, "outcome": "failed"}, "wait_already_resolved"),
        ({"generation": 1, "outcome": "met", "key": "other"}, "stale_wait"),
    ):
        with pytest.raises(WaitResumeError) as refused:
            await a.queue.resume_wait(
                rt.task_id, **{"key": "await_review", **kwargs}, resolved_by="user:test"
            )
        assert (refused.value.status, refused.value.code) == (409, code)

    async with rt.factory() as db:
        target = await get_work_item(db, user_email=OWNER, item_id=f"task:{rt.task_id}")
    assert target is not None
    assert [(stage.id, stage.state) for stage in target.item.stages] == [
        ("await_review", "done"),
        ("report", "done"),
    ]
    assert target.item.stages[0].evidence[0].url == "https://git.example.org/pr/12"


def _remediation_workflow() -> Workflow:
    """The pattern of docs/specs/work-board-v2.md §5, with a deterministic remediation."""
    return Workflow(
        workflow_id="wf-remediate",
        name="Watch the deploy",
        steps=[
            StepDefinition(
                name="await_deploy",
                type="wait",
                on_error="continue",
                wait={"key": "await_deploy", "until_text": "Deploy ok", "timeout_seconds": 86400},
            ),
            StepDefinition(
                name="route_deploy",
                type="condition",
                condition={
                    "if": "{{ steps.await_deploy.outputs.outcome == 'failed' }}",
                    "then": "fix_deploy",
                    "else": "report",
                },
            ),
            StepDefinition(
                name="fix_deploy",
                type="condition",
                condition={"if": "{{ true }}", "then": "report", "output": {"summary": "Fixed"}},
            ),
            StepDefinition(name="report", type="complete", complete={"summary": "Reported"}),
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "remediated"), [("failed", True), ("met", False)])
async def test_a_failed_watch_routes_to_remediation_and_a_met_one_skips_it(
    tmp_path, database, outcome, remediated
) -> None:
    rt = await _runtime(tmp_path, database)
    replica = _Replica(rt.factory)
    workflow = _remediation_workflow()
    await _open_wait(rt, replica, workflow)
    await replica.queue.resume_wait(
        rt.task_id, key="await_deploy", generation=1, outcome=outcome, resolved_by="user:test"
    )
    done = await replica.run(rt, await replica.store.claim_ready(), workflow)
    assert done.status == TaskStatus.COMPLETED
    outputs = done.workflow_state.step_outputs
    assert outputs["await_deploy"]["outputs"]["outcome"] == outcome
    assert ("fix_deploy" in outputs) is remediated
    assert outputs["report"]["summary"] == "Reported"


async def _expire(rt: SimpleNamespace) -> None:
    async with rt.factory() as db:
        row = await db.get(TaskRow, rt.task_id)
        state = dict(row.workflow_state)
        payload = dict(state["pending_pause_payload"])
        payload["deadline"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        state["pending_pause_payload"] = payload
        row.workflow_state = state
        await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(("on_timeout", "status"), [("fail", "failed"), ("continue", "completed")])
async def test_timeout_reconcilers_on_two_replicas_end_a_wait_once(
    tmp_path, database, on_timeout, status
) -> None:
    rt = await _runtime(tmp_path, database)
    a, b = _Replica(rt.factory), _Replica(rt.factory)
    workflow = _workflow(on_timeout=on_timeout)
    await _open_wait(rt, a, workflow)
    reconcilers = [WorkflowWaitTimeouts(rt.factory, replica.queue) for replica in (a, b)]
    # Not due yet: nothing ends.
    assert [await reconciler.reconcile() for reconciler in reconcilers] == [0, 0]
    await _expire(rt)
    ended = await asyncio.gather(*(reconciler.reconcile() for reconciler in reconcilers))
    assert sorted(ended) == [0, 1]
    finished = await b.run(rt, await b.store.claim_ready(), workflow)
    assert finished.status.value == status
    assert finished.workflow_state.step_outputs["await_review"]["outputs"]["outcome"] == "timeout"


@pytest.mark.asyncio
async def test_timeout_racing_a_resume_settles_one_outcome(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    a, b = _Replica(rt.factory), _Replica(rt.factory)
    workflow = _workflow(on_error="continue", on_timeout="continue")
    await _open_wait(rt, a, workflow)
    await _expire(rt)

    async def resume() -> bool:
        try:
            return (
                await a.queue.resume_wait(
                    rt.task_id,
                    key="await_review",
                    generation=1,
                    outcome="met",
                    resolved_by="user:test",
                )
            ).resumed
        except WaitResumeError as exc:
            assert exc.code == "wait_already_resolved"
            return False

    resumed, ended = await asyncio.gather(
        resume(), WorkflowWaitTimeouts(rt.factory, b.queue).reconcile()
    )
    assert int(resumed) + ended == 1
    runs = await _wait_runs(rt)
    recorded = runs[0].runtime_info["wait"]["resolution"]["outcome"]
    done = await b.run(rt, await b.store.claim_ready(), workflow)
    assert done.workflow_state.step_outputs["await_review"]["outputs"]["outcome"] == recorded


@pytest.mark.asyncio
async def test_restart_before_the_pause_was_saved_keeps_generation_and_deadline(
    tmp_path, database
) -> None:
    rt = await _runtime(tmp_path, database)
    a = _Replica(rt.factory)
    workflow = _workflow()
    first = await _open_wait(rt, a, workflow)
    # The owner crashed after recording the wait on its step run but before the task
    # pause was saved: the task is running again for whoever takes it over.
    async with rt.factory() as db:
        row = await db.get(TaskRow, rt.task_id)
        state = dict(row.workflow_state)
        state.update(status="running", pending_pause_type=None, pending_pause_payload=None)
        row.workflow_state = state
        row.status = "running"
        await db.commit()
    b = _Replica(rt.factory)
    again = await _open_wait(rt, b, workflow)
    assert (again["generation"], again["deadline"], again["step_run_id"]) == (
        first["generation"],
        first["deadline"],
        first["step_run_id"],
    )
    assert len(await _wait_runs(rt)) == 1
    # The owner's plain resume does not end a watch; only its key does.
    with pytest.raises(ValueError, match="watched condition"):
        await b.queue.resume_task(rt.task_id)


@pytest.mark.asyncio
async def test_crash_after_a_resume_continues_from_the_recorded_outcome(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    a = _Replica(rt.factory)
    workflow = _workflow()
    await _open_wait(rt, a, workflow)
    await a.queue.resume_wait(
        rt.task_id, key="await_review", generation=1, outcome="met", resolved_by="user:test"
    )
    # The replica that took the task moved the run back to running and died before
    # it saved the step output.
    async with rt.factory() as db:
        run = (await _wait_runs(rt))[0]
        row = await db.get(StepRun, run.step_run_id)
        row.status = "running"
        task = await db.get(TaskRow, rt.task_id)
        task.status = "running"
        await db.commit()
        classification, _details = await a.queue._classify_crash_recovery(_row_to_task_model(task))
    assert classification == "safe_before_tool_dispatch"
    b = _Replica(rt.factory)
    done = await b.run(rt, await b.store.claim_existing(rt.task_id, statuses={"running"}), workflow)
    assert done.status == TaskStatus.COMPLETED
    assert done.workflow_state.step_outputs["await_review"]["outputs"]["outcome"] == "met"


@pytest.mark.asyncio
async def test_expired_waits_are_found_before_older_unexpired_ones(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    now = datetime.now(UTC)
    async with rt.factory() as db:
        for task_id, updated, deadline in (
            ("watch-long", now - timedelta(days=3), now + timedelta(days=30)),
            ("watch-due", now, now - timedelta(seconds=1)),
            ("watch-later", now - timedelta(days=1), now + timedelta(seconds=30)),
        ):
            db.add(
                TaskRow(
                    task_id=task_id,
                    title=task_id,
                    agent_id="agent-1",
                    created_by=OWNER,
                    status="paused",
                    updated_at=updated,
                    workflow_state={
                        "pending_pause_type": "watch",
                        "pending_pause_payload": {
                            "pause_id": f"sr-{task_id}",
                            "key": "k",
                            "generation": 1,
                            "deadline": wait_timestamp(deadline),
                        },
                    },
                )
            )
        await db.commit()
    found = await expired_waits(rt.factory, now=now, limit=1)
    assert [wait.task_id for wait in found] == ["watch-due"]
    later = await expired_waits(rt.factory, now=now + timedelta(minutes=1))
    assert [wait.task_id for wait in later] == ["watch-due", "watch-later"]


@pytest.mark.asyncio
async def test_each_entry_is_a_new_generation(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    replica = _Replica(rt.factory)
    workflow = Workflow(
        workflow_id="wf-loop",
        name="Watch twice",
        steps=[
            StepDefinition(
                name="await_review",
                type="wait",
                wait={"key": "await_review", "until_text": "Approved", "timeout_seconds": 3600},
            ),
            StepDefinition(
                name="again",
                type="condition",
                condition={
                    # Loops back once, then the budget is spent and it continues.
                    "if": "{{ true }}",
                    "then": "await_review",
                    "max_loop_iterations": 1,
                    "on_exhausted": "continue",
                },
            ),
            StepDefinition(name="report", type="complete", complete={"summary": "Done"}),
        ],
    )
    first = await _open_wait(rt, replica, workflow)
    await replica.queue.resume_wait(
        rt.task_id,
        key="await_review",
        generation=first["generation"],
        outcome="met",
        resolved_by="user:test",
    )
    paused = await replica.run(rt, await replica.store.claim_ready(), workflow)
    assert paused.status == TaskStatus.PAUSED
    second = (await _row(rt)).workflow_state["pending_pause_payload"]
    assert second["generation"] == first["generation"] + 1
    with pytest.raises(WaitResumeError) as stale:
        await replica.queue.resume_wait(
            rt.task_id,
            key="await_review",
            generation=second["generation"] + 1,
            outcome="met",
            resolved_by="user:test",
        )
    assert stale.value.code == "stale_wait"


@pytest.mark.asyncio
async def test_workflow_resume_needs_the_same_owner_origin_and_project(tmp_path, database) -> None:
    rt = await _runtime(tmp_path, database)
    replica = _Replica(rt.factory)
    await _open_wait(rt, replica, _workflow())
    async with rt.factory() as db:
        target = await db.get(TaskRow, rt.task_id)
        target.origin_type, target.origin_id = "app", "setup-1"
        db.add(User(email="other@example.com"))
        await db.flush()
        for task_id, created_by, origin_id in (
            ("caller-same", OWNER, "setup-1"),
            ("caller-other-origin", OWNER, "setup-2"),
            ("caller-other-owner", "other@example.com", "setup-1"),
        ):
            db.add(
                TaskRow(
                    task_id=task_id,
                    title="Sweep",
                    agent_id="agent-1",
                    created_by=created_by,
                    status="running",
                    origin_type="app",
                    origin_id=origin_id,
                )
            )
        await db.commit()

    arguments = {
        "work_id": f"task:{rt.task_id}",
        "key": "await_review",
        "generation": 1,
        "outcome": "met",
    }
    # The tool belongs to declared deterministic steps: a model turn of the same task,
    # which has no workflow step scope, is refused before anything changes.
    loop = AgentLoop.__new__(AgentLoop)
    loop._task_queue = replica.queue
    loop.session_manager = SimpleNamespace(session_factory=rt.factory)
    model_turn = await loop._handle_work_control(
        ToolCall(call_id="call-model", name="work_resume", arguments=arguments),
        ctx=SimpleNamespace(task_id="caller-same", workflow_step_scope=None),
    )
    assert model_turn.is_error and model_turn.metadata["code"] == "workflow_step_only"
    assert (await _row(rt)).status == "paused"

    for caller in ("caller-other-origin", "caller-other-owner", None):
        with pytest.raises(WaitResumeError) as refused:
            await resume_from_workflow(
                rt.factory, replica.queue, caller_task_id=caller, arguments=arguments
            )
        assert refused.value.status == 403
    with pytest.raises(WaitResumeError) as unknown:
        await resume_from_workflow(
            rt.factory,
            replica.queue,
            caller_task_id="caller-same",
            arguments={**arguments, "work_id": "task:missing"},
        )
    assert unknown.value.status == 403
    step = await loop._handle_work_control(
        ToolCall(call_id="call-step", name="work_resume", arguments=arguments),
        ctx=SimpleNamespace(
            task_id="caller-same", workflow_step_scope=SimpleNamespace(tool="work_resume")
        ),
    )
    assert not step.is_error, step.output
    result = json.loads(step.output)
    assert (result["resumed"], result["outcome"]) == (True, "met")
    repeated = await resume_from_workflow(
        rt.factory, replica.queue, caller_task_id="caller-same", arguments=arguments
    )
    assert repeated["resumed"] is False


def test_workflows_without_wait_or_stage_keep_their_pinned_digest() -> None:
    workflow = Workflow(
        workflow_id="wf-pinned",
        name="Pinned",
        steps=[
            StepDefinition(name="work", type="run", instruction="Do it"),
            StepDefinition(name="report", type="complete", complete={"summary": "Done"}),
        ],
    )
    dumped = workflow.model_dump(mode="json", exclude_none=True)
    assert all("wait" not in step and "stage" not in step for step in dumped["steps"])
    # Computed from the definition as it was stored before wait steps existed.
    assert canonical_workflow_digest(workflow) == canonical_workflow_digest(dumped)
