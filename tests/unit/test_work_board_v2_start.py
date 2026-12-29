"""Board start with a pipeline, its authorization record, agent slots and ``work_start``.

docs/specs/work-board-v2.md §4 and §9: the server checks the pipeline and the stages
a start authorizes, records them on the task, queues work over the agent's
``max_parallel`` and starts it when a slot frees; a workflow task starts work only
as its own owner and never authorizes more than the pipeline's default.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from cognis.core.agent_loop import AgentLoop
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.invariants.work_slots import WorkSlotAdmission
from cognis.core.rich_work import RichWork
from cognis.core.task_execution import TaskExecutionStore
from cognis.models.tool import ToolCall
from cognis.store.models import Task
from cognis.store.queries import add_task_dependency, create_task, create_workflow
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401
from tests.unit.test_rich_work_start import ROWS, _start

PIPELINE = {
    "id": "fix_and_ship",
    "label": "Fix and ship",
    "workflow": "wf_pipeline",
    "authorize_default": ["investigate"],
    "stages": [
        {"id": "investigate", "kind": "agent", "label": "Investigate"},
        {"id": "reply", "kind": "communication", "label": "Reply"},
        {"id": "publish", "kind": "action", "label": "Publish", "authorizable": False},
    ],
}


def _body(agent_id: str, *, max_parallel: int = 2, rows=None) -> dict:
    return {
        "type": "report",
        "title": "Issues",
        "blocks": [
            {
                "type": "data_table",
                "id": "issues",
                "layout": "items",
                "row_key": "id",
                "columns": [{"key": key, "label": key} for key in ("title", "system", "state")],
                "rows": rows if rows is not None else ROWS,
                "item": {
                    "title_column": "title",
                    "work": {
                        "verbs": [
                            {"id": "fix", "label": "Fix", "mode": "task", "workflow": "wf_fix"},
                            {"id": "discuss", "label": "Discuss", "mode": "conversation"},
                        ],
                        "agents": [{"id": agent_id, "max_parallel": max_parallel}],
                        "pipelines": [PIPELINE],
                        "context": {"system_column": "system"},
                    },
                },
            }
        ],
    }


async def _setup(h, **body):
    async with h.factory() as db:
        for workflow_id in ("wf_fix", "wf_pipeline"):
            await create_workflow(
                db,
                workflow_id=workflow_id,
                name=workflow_id,
                owner_email=OWNER,
                definition={
                    "workflow_id": workflow_id,
                    "name": workflow_id,
                    "steps": [{"name": "work", "type": "run", "prompt": "{{ vars.brief }}"}],
                },
            )
        await db.commit()
    return await publish(h, body=_body(h.agent_id, **body))


async def _task(h, item_id: str) -> Task:
    async with h.factory() as db:
        return await db.get(Task, item_id.removeprefix("task:"))


@pytest.mark.asyncio
async def test_pipeline_start_records_and_exposes_its_authorization(actions):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    document = await _setup(h)

    started = await _start(
        client,
        document,
        pipeline="fix_and_ship",
        authorize=["investigate", "reply"],
        text="Reply to the reporter yourself.",
    )
    assert started.status_code == 201, started.text
    item = started.json()["work_item"]
    authorization = item["authorization"]
    assert authorization["stages"] == ["investigate", "reply"]
    assert authorization["by"] == OWNER
    assert (authorization["pipeline"], authorization["text"]) == (
        "fix_and_ship",
        "Reply to the reporter yourself.",
    )
    task = await _task(h, item["id"])
    # The pipeline's workflow runs, not the verb's.
    assert task.workflow_id == "wf_pipeline"
    assert task.work_authorization["stages"] == ["investigate", "reply"]

    # Without a list, the pipeline's default applies.
    default = await _start(client, document, key="ISS-2", pipeline="fix_and_ship")
    assert default.json()["work_item"]["authorization"]["stages"] == ["investigate"]


@pytest.mark.asyncio
async def test_undeclared_pipelines_and_stages_are_refused(actions):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    document = await _setup(h)

    async def refused(**values):
        response = await _start(client, document, **values)
        return response.status_code, response.json()["detail"]["code"]

    assert await refused(pipeline="ship_it") == (422, "pipeline_not_declared")
    assert await refused(pipeline="fix_and_ship", authorize=["deploy"]) == (
        422,
        "stage_not_authorizable",
    )
    # A `never` stage (authorizable: false) cannot be authorized at the start.
    assert await refused(pipeline="fix_and_ship", authorize=["publish"]) == (
        422,
        "stage_not_authorizable",
    )
    # No pipeline, nothing to authorize.
    assert await refused(authorize=["investigate"]) == (422, "stage_not_authorizable")
    assert await refused(verb="discuss", pipeline="fix_and_ship") == (
        422,
        "pipeline_not_applicable",
    )


@pytest.mark.asyncio
async def test_work_over_the_agent_limit_waits_queued_until_a_slot_frees(actions):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    rows = [{**ROWS[0], "id": f"ISS-{n}"} for n in range(1, 4)]
    document = await _setup(h, max_parallel=2, rows=rows)

    items = []
    for key in ("ISS-1", "ISS-2", "ISS-3"):
        response = await _start(client, document, key=key)
        assert response.status_code == 201, response.text
        items.append(response.json()["work_item"])
    assert [item["state"] for item in items] == ["queued"] * 3
    tasks = [await _task(h, item["id"]) for item in items]
    assert [task.status for task in tasks] == ["ready", "ready", "queued"]

    admission = WorkSlotAdmission(h.factory, SimpleNamespace(wake=AsyncMock()))
    # Still full: nothing moves.
    assert await admission.reconcile() == 0
    async with h.factory() as db:
        (await db.get(Task, tasks[0].task_id)).status = "completed"
        await db.commit()
    assert await admission.reconcile() == 1
    assert (await _task(h, items[2]["id"])).status == "ready"


async def _set(h, item: dict, status: str) -> None:
    async with h.factory() as db:
        (await db.get(Task, item["id"].removeprefix("task:"))).status = status
        await db.commit()


@pytest.mark.asyncio
async def test_resumed_and_dependent_work_waits_for_its_slot(actions):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    rows = [{**ROWS[0], "id": f"ISS-{n}"} for n in range(1, 6)]
    document = await _setup(h, max_parallel=2, rows=rows)
    items = []
    for key in ("ISS-1", "ISS-2", "ISS-3"):
        response = await _start(client, document, key=key)
        items.append(response.json()["work_item"])
    one, two, three = items
    admission = WorkSlotAdmission(h.factory, SimpleNamespace(wake=AsyncMock()))
    store = TaskExecutionStore(
        h.factory, owner_id="replica", max_active_global=10, max_active_per_agent=10
    )

    # ISS-2 pauses on a wait, which frees its slot for ISS-3.
    await _set(h, one, "running")
    await _set(h, two, "paused")
    assert await admission.reconcile() == 1
    await _set(h, three, "running")
    # The wait resolves while the slot is full: ISS-2 is ready but does not start.
    await _set(h, two, "ready")
    assert await store.claim_ready() is None
    # An operator resume does not start it either.
    await _set(h, two, "paused")
    assert await store.claim_paused(two["id"].removeprefix("task:")) is None
    await _set(h, two, "ready")
    # It also keeps its place: later work stays queued behind it.
    four = (await _start(client, document, key="ISS-4")).json()["work_item"]
    await _set(h, one, "completed")
    assert await admission.reconcile() == 0
    claim = await store.claim_ready()
    assert claim is not None and claim.task_id == two["id"].removeprefix("task:")
    assert (await _task(h, four["id"])).status == "queued"

    # Queued work whose dependency is unfinished is skipped when a slot frees.
    async with h.factory() as db:
        await add_task_dependency(
            db, four["id"].removeprefix("task:"), three["id"].removeprefix("task:")
        )
        await db.commit()
    await _set(h, two, "completed")
    five = (await _start(client, document, key="ISS-5")).json()["work_item"]
    assert (await _task(h, five["id"])).status == "ready"
    assert (await _task(h, four["id"])).status == "queued"


@pytest.mark.asyncio
async def test_work_start_runs_as_the_calling_tasks_owner(actions):  # noqa: F811
    h, service, client = actions
    work = RichWork(actions=service)
    document = await _setup(h)

    async def caller(owner: str, status: str = "running") -> str:
        async with h.factory() as db:
            row = await create_task(
                db, created_by=owner, agent_id=h.agent_id, title="Intake", status=status
            )
            await db.commit()
            return row.task_id

    arguments = {
        "document_id": document.lineage_id,
        "block_id": "issues",
        "key": "ISS-1",
        "verb": "fix",
        "pipeline": "fix_and_ship",
    }
    mine = await caller(OWNER)
    item, created = await work.start_from_task(
        caller_task_id=mine, call_id="call_1", arguments=arguments
    )
    assert created is True
    assert item.authorization is not None
    assert (item.authorization.stages, item.authorization.by) == (["investigate"], f"task:{mine}")
    # A replayed call returns its work.
    again, created = await work.start_from_task(
        caller_task_id=mine, call_id="call_1", arguments=arguments
    )
    assert (again.id, created) == (item.id, False)

    # A workflow never authorizes more than the pipeline's default.
    with pytest.raises(FeedbackError) as wider:
        await work.start_from_task(
            caller_task_id=mine,
            call_id="call_2",
            arguments={**arguments, "key": "ISS-2", "authorize": ["investigate", "reply"]},
        )
    assert wider.value.code == "stage_not_authorizable"

    # Someone else's task, a task that is not running, or none at all: no start.
    for task_id in (await caller(OTHER), await caller(OWNER, status="completed"), None):
        with pytest.raises(FeedbackError) as refused:
            await work.start_from_task(
                caller_task_id=task_id, call_id=uuid4().hex, arguments=arguments
            )
        assert refused.value.status in {403, 404}

    # Through the tool: only a declared workflow step may call it, and errors stay results.
    loop = AgentLoop.__new__(AgentLoop)
    loop._rich_work = work
    call = ToolCall(call_id="call_3", name="work_start", arguments={**arguments, "key": "ISS-2"})
    model_turn = await loop._handle_work_control(
        call, ctx=SimpleNamespace(task_id=mine, workflow_step_scope=None)
    )
    assert model_turn.is_error and model_turn.metadata["code"] == "workflow_step_only"
    declared = SimpleNamespace(tool="work_start")
    # A program's nested call carries its step's scope but declares nothing itself.
    nested = ToolCall(
        call_id="call_4",
        name="work_start",
        arguments=call.arguments,
        runtime_metadata={"_program_caller": "call_program"},
    )
    refused = await loop._handle_work_control(
        nested, ctx=SimpleNamespace(task_id=mine, workflow_step_scope=declared)
    )
    assert refused.is_error and refused.metadata["code"] == "workflow_step_only"
    other_tool = await loop._handle_work_control(
        call, ctx=SimpleNamespace(task_id=mine, workflow_step_scope=SimpleNamespace(tool="bash"))
    )
    assert other_tool.is_error and other_tool.metadata["code"] == "workflow_step_only"
    step = await loop._handle_work_control(
        call, ctx=SimpleNamespace(task_id=mine, workflow_step_scope=declared)
    )
    result = json.loads(step.output)
    assert (result["status"], result["created"]) == ("ok", True)
    assert result["work_item"]["authorization"]["by"] == f"task:{mine}"
    foreign = await loop._handle_work_control(
        call, ctx=SimpleNamespace(task_id=await caller(OTHER), workflow_step_scope=declared)
    )
    # Another person's task does not even see the document.
    assert foreign.is_error and json.loads(foreign.output)["http_status"] == 404
