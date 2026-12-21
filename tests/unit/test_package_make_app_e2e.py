"""End to end: a legacy app document becomes an app, keeps working, and is let go intact.

Shaped like a hand-made app: a Rich document with a viewer identity, a JSON data file
its live data reads, an action that patches the file, and a schedule whose workflow
writes the same file. The document is made an app and applied through the package
service, then rendered through the data route, its action admitted over HTTP and run by
the real workflow engine, and its schedule fired by the real scheduler and run the same
way, writing the same file. Removing the app and uninstalling its release lets
everything go as it was. Intaris is a stub that approves every call; SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from cognis.api.package_models import PackageMakeAppRequest, PackagePlanRequest
from cognis.core.events import EventBus
from cognis.core.packages.make_app import make_app
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.core.packages.store_client import OfficialStoreClient, StoreTransport
from cognis.core.runtime import ResolvedStepRuntime
from cognis.core.schedule_management import create_user_schedule
from cognis.core.scheduler import Scheduler
from cognis.core.task_queue import TaskQueue, _row_to_task_model
from cognis.core.tool_router import ToolRouter
from cognis.core.workflow_management import create_user_workflow
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.models.session import ConversationContext, ConversationModel, SessionModel
from cognis.models.task import TaskStatus
from cognis.models.tool import EvaluationResult
from cognis.settings_schema import OFFICIAL_STORE_ENABLED_KEY
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    DeliverableRow,
    PackageLedgerRow,
    Schedule,
    Task,
    WorkflowRow,
)
from cognis.store.queries import (
    create_conversation,
    create_session,
    upsert_setting,
)
from cognis.tools.builtin.artifact_tools import ARTIFACT_GET_CONTENT_TOOL, ARTIFACT_WRITE_TOOL
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.package_env import _no_store_requests
from tests.unit.test_feedback_runtime import OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401
from tests.unit.test_workflow_deterministic_execution import (
    _DeterministicAgentLoop,
    _engine_runtime,
)


def appended(head: str, grams: Any) -> dict[str, Any]:
    """A fixed step that appends one bag to the coffee file's ``head`` revision."""
    return {
        "name": "append",
        "type": "tool_call",
        "tool_call": {
            "tool": "artifact_write",
            "allow_side_effects": True,
            "args": {
                "supersedes": head,
                "patch": [{"op": "add", "path": "/bags/-", "value": grams}],
            },
        },
    }


def restock(data: str) -> list[dict[str, Any]]:
    """A refresh workflow as hand-made apps have it: read the file's newest revision, add a bag."""
    return [
        {
            "name": "read",
            "type": "tool_call",
            "tool_call": {"tool": "artifact_get_content", "args": {"artifact_id": data}},
        },
        appended("{{ steps.read.outputs.artifact_id }}", 500),
    ]


async def engine_for(h: Any, tmp_path: Any) -> Any:
    """The real workflow engine with artifact_write, on the harness store, Intaris approving."""
    guards = AsyncMock()
    guards.evaluate.return_value = EvaluationResult(decision="approve", call_id=uuid4().hex)
    router = ToolRouter(guardrails=guards, artifact_store=h.store, session_factory=h.factory)

    class ArtifactLoop(_DeterministicAgentLoop):
        async def execute_controller_tool(self, ctx, call):  # type: ignore[no-untyped-def]
            return await router.execute(
                call,
                ctx.session,
                ctx.agent,
                ctx.tool_registry,
                executor=ctx.executor_connection,
                workflow_step_scope=ctx.workflow_step_scope,
            )

    _, _, engine, _, _ = await _engine_runtime(
        tmp_path, agent_loop=ArtifactLoop(), database_engine=h.engine
    )
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=ARTIFACT_WRITE_TOOL))
    registry.register(RegisteredTool(definition=ARTIFACT_GET_CONTENT_TOOL))

    async def runtime(**kwargs: Any) -> ResolvedStepRuntime:
        return ResolvedStepRuntime(
            tool_registry=registry,
            executor_connection=SimpleNamespace(executor_id="action-executor"),
            cleanup=AsyncMock(),
            executor_environment=None,
        )

    async def sessions(task: Any, step_def: Any, agent: Any, **kwargs: Any) -> Any:
        async with h.factory() as db:
            conversation = await create_conversation(db, OWNER, h.agent_id, "agent_task")
            session = await create_session(db, conversation.conversation_id, OWNER, h.agent_id)
            await db.commit()
        return (
            ConversationModel(
                conversation_id=conversation.conversation_id,
                user_email=OWNER,
                agent_id=h.agent_id,
                context=ConversationContext(type="agent_task"),
            ),
            SessionModel.model_validate(session, from_attributes=True),
            False,
        )

    engine._resolve_step_runtime = runtime
    engine._reuse_or_create_step_session = sessions
    engine._session_manager.refresh_intaris_session_policy = AsyncMock(
        return_value={"evaluation_policy_version": "hybrid_v1"}
    )
    engine._providers.guardrails.report_reasoning = guards.report_reasoning
    engine._providers.guardrails.read_events = AsyncMock(return_value=SimpleNamespace(events=[]))
    engine._session_cache = SimpleNamespace(
        refresh=AsyncMock(return_value=SimpleNamespace(last_event_seq=0)),
        get_entry=lambda session_id: None,
        reset_step_tool_state=AsyncMock(),
        invalidate_canonical=AsyncMock(),
    )
    return engine


@pytest.mark.asyncio
async def test_a_legacy_app_becomes_an_app_keeps_working_and_is_let_go_intact(
    actions,  # noqa: F811
    tmp_path,
):
    h, rich_actions, client = actions
    async with h.factory() as db:
        agent = await db.get(Agent, h.agent_id)
        agent.status = "active"
        await upsert_setting(db, OFFICIAL_STORE_ENABLED_KEY, False, "packages")
        await db.commit()

    # -- the legacy app, made by hand --------------------------------------------------
    source = await h.source(b'{"bags": []}', "application/json", "coffee.json")
    data = source.source.content_ref
    document = await publish(
        h,
        body={
            "type": "report",
            "title": "Káva",
            "metadata": {
                "viewer_identity": {"label": "Káva", "icon": {"name": "flag"}, "accent": "amber"}
            },
            "data_sources": {"coffee": {"artifact": data}},
            "actions": {
                "add_bag": {
                    "label": "I bought coffee",
                    "inputs": {"grams": {"type": "number", "min": 50, "max": 2000, "default": 250}},
                    "workflow": {"steps": [appended("{{ sources.coffee }}", "{{ inputs.grams }}")]},
                }
            },
            "blocks": [
                {
                    "type": "metric",
                    "label": "Bags",
                    "value": {"query": "SELECT len(bags) AS value FROM coffee"},
                },
                {"type": "action", "title": "I bought coffee", "run": "add_bag"},
            ],
        },
    )
    lineage = document.lineage_id or document.deliverable_id
    await create_user_workflow(
        session_factory=h.factory,
        owner_email=OWNER,
        payload={"workflow_id": "wf_restock", "name": "Restock", "steps": restock(data)},
    )
    registry = WorkflowRegistry(h.factory)
    schedule = await create_user_schedule(
        session_factory=h.factory,
        scheduler=None,
        workflow_registry=registry,
        owner_email=OWNER,
        payload={
            "name": "Daily coffee",
            "schedule_type": "cron",
            "cron_expr": "30 9 * * *",
            "timezone": "Europe/Prague",
            "agent_id": h.agent_id,
            "workflow_id": "wf_restock",
            "task_template": {"title": "Restock", "description": "Add a bag.", "vars": {}},
            "enabled": True,
            "precheck": False,
            "trigger_lineages": [],
        },
        creation_origin="owner_configured",
        configured_by_agent_id=None,
    )

    async def bags() -> int:
        response = await client.get(
            f"/api/v1/deliverables/{document.deliverable_id}/data",
            headers={"x-test-user": OWNER},
        )
        assert response.status_code == 200, response.text
        block = response.json()["blocks"]["$.blocks[0]"]
        assert block["status"] not in {"stale", "failed", "unavailable"}, block
        return int(block["fields"]["value"])

    async def heads() -> list[tuple[str, int, str | None]]:
        async with h.factory() as db:
            return [
                (row.artifact_id, row.revision or 1, row.owner_email)
                for row in await db.scalars(
                    select(ArtifactRecordRow)
                    .where(ArtifactRecordRow.lineage_id == data)
                    .order_by(ArtifactRecordRow.revision)
                )
            ]

    async def objects() -> dict[str, Any]:
        async with h.factory() as db:
            head = await db.get(DeliverableRow, document.deliverable_id)
            schedule_row = await db.get(Schedule, schedule.schedule_id)
            workflow_row = await db.get(WorkflowRow, "wf_restock")
        assert head is not None and schedule_row is not None and workflow_row is not None
        return {
            "document": (head.lineage_id, head.owner_email, head.owner_agent_id, head.project_id),
            "schedule": (
                schedule_row.workflow_id,
                schedule_row.enabled,
                schedule_row.creation_origin,
                schedule_row.created_by,
            ),
            "workflow": (workflow_row.owner_email, workflow_row.definition),
        }

    assert await bags() == 0
    before = await objects()

    # -- make it an app, review, apply --------------------------------------------------
    official = OfficialStoreClient(
        h.factory, StoreTransport(h.factory, httpx.MockTransport(_no_store_requests))
    )
    service = PackageService(
        PackageRuntime(h.factory, h.store, official, controller_owner_id="controller:e2e")
    )
    try:
        made = await make_app(service, OWNER, PackageMakeAppRequest(document_id=lineage))
        assert [(op.kind, op.resource_id, op.action) for op in made.plan.operations] == [
            ("rich_document", lineage, "adopt"),
            ("data_artifact", data, "adopt"),
            ("workflow", "wf_restock", "adopt"),
            ("schedule", schedule.schedule_id, "adopt"),
        ]
        assert made.summary == (
            "Káva becomes an app. It keeps your document, its data (coffee.json), 1 workflow "
            "and 1 schedule. Nothing is copied or deleted."
        )
        applied = await service.apply_plan(OWNER, made.plan.plan_id, made.plan.plan_hash)
        assert applied.status == "applied", applied
        configuration_id = str(applied.configuration_id)

        # In the dock and in Library Apps, by the same IDs; nothing in them changed.
        (app,) = await service.read_configurations(OWNER)
        assert (app.id, app.entry and app.entry.id) == (configuration_id, lineage)
        assert await service.entry_configuration_id(OWNER, lineage) == configuration_id
        detail = await service.get_configuration(OWNER, configuration_id)
        assert {(item.kind, item.resource_id) for item in detail.resources} == {
            ("rich_document", lineage),
            ("data_artifact", data),
            ("workflow", "wf_restock"),
            ("schedule", schedule.schedule_id),
        }
        assert await objects() == before
        assert await bags() == 0

        # -- the schedule still runs and writes the same file -------------------------
        engine = await engine_for(h, tmp_path)

        class Agents:
            async def get(self, agent_id: str, *, owner_email: str) -> Any:
                return SimpleNamespace(owner_email=OWNER)

        async def run(task_id: str) -> Any:
            """Start the task through the real task queue, which runs the real engine."""
            async with h.factory() as db:
                row = await db.get(Task, task_id)
                assert row is not None and row.status == "ready", row and row.status
                queue_name = row.queue_name
            queue = TaskQueue(
                session_factory=h.factory,
                workflow_engine=engine,
                workflow_registry=registry,
                event_bus=EventBus(),
                agent_registry=Agents(),
            )
            # A fired task becomes claimable at its fire time, which SQLite's clock rounds
            # down to the second: pick again until the queue starts it, as its timer would.
            for _ in range(30):
                await queue._try_pick_and_run(queue_name=queue_name)
                if task_id in queue._active_runs:
                    break
                await asyncio.sleep(0.1)
            await queue._active_runs[task_id]
            async with h.factory() as db:
                return _row_to_task_model(await db.get(Task, task_id))

        scheduler = Scheduler(h.factory, rich_actions.queue, EventBus(), workflow_registry=registry)
        fired = await scheduler.trigger_now(schedule.schedule_id)
        assert fired is not None
        result = await run(fired)
        assert result.status == TaskStatus.COMPLETED, result.workflow_state.step_outputs
        assert await bags() == 1

        # -- the document's action still works ----------------------------------------
        response = await client.post(
            f"/api/v1/deliverables/{document.deliverable_id}/actions/add_bag/runs",
            headers={"x-test-user": OWNER},
            json={"idempotency_key": uuid4().hex, "inputs": {"grams": 250}},
        )
        assert response.status_code == 200, response.text
        result = await run(response.json()["task_id"])
        assert result.status == TaskStatus.COMPLETED, result.workflow_state.step_outputs
        assert await bags() == 2
        revisions = await heads()
        assert [revision for _, revision, _ in revisions] == [1, 2, 3]
        assert {owner for _, _, owner in revisions} == {OWNER}
        last = revisions[-1][0]
        async with h.factory() as db:
            row = await db.get(ArtifactRecordRow, last)
        assert row is not None
        content, _ = await h.store.async_load(row.namespace, row.object_id, row.filename)
        assert json.loads(content) == {"bags": [500, 250]}

        # -- removing the app lets everything go intact -------------------------------
        removal = await service.create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=made.package_id, action="remove", configuration_id=configuration_id
            ),
        )
        assert {(op.action, op.detail) for op in removal.operations} == {("kept", "detached")}
        assert (await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)).status == (
            "applied"
        )
        await service.store.lifecycle.remove(OWNER, made.package_id, "user", None)
        async with h.factory() as db:
            assert not list(await db.scalars(select(PackageLedgerRow.resource_id)))
        assert await service.read_configurations(OWNER) == []
        assert await objects() == before
        assert await heads() == revisions
        assert await bags() == 2
        # Let go, it still runs as the plain schedule it was and writes the same file.
        fired = await scheduler.trigger_now(schedule.schedule_id)
        assert fired is not None
        result = await run(fired)
        assert result.status == TaskStatus.COMPLETED, result.workflow_state.step_outputs
        assert await bags() == 3
        assert [revision for _, revision, _ in await heads()] == [1, 2, 3, 4]
    finally:
        await official.aclose()
