"""A gate shows a draft; the approved (possibly edited) text is what later steps read."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from cognis.core.agent_loop import PauseWaiter
from cognis.core.events import EventBus
from cognis.core.gate_drafts import GateDraftConflict, GateDraftError
from cognis.core.management import resolve_task_pause_action, task_pending_pause_response
from cognis.core.notifications import NotificationService
from cognis.core.task_queue import _row_to_task_model
from cognis.core.work_authorization import bind_to_workflow
from cognis.core.work_items import task_work_item
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.models.task import WorkAuthorization
from cognis.models.workflow import (
    GateConfig,
    StepDefinition,
    StepOutput,
    StepStage,
    Workflow,
    WorkflowState,
    canonical_workflow_digest,
)
from cognis.store.models import NotificationRow, Task
from cognis.store.queries import create_conversation, create_task
from tests.unit.test_task_queue import _bootstrap_db
from tests.unit.test_workflow_engine_runtime import _build_engine

DRAFT = "Díky za review ☃\n\n- opraveno\n- otestováno\n"
GATE = {
    "message": "Post this reply?",
    "draft": {"text": "{{ steps.draft.outputs.text }}", "max_length": 200},
    "options": [
        {"label": "Post", "action": "continue", "edit": True},
        {"label": "Approve as is", "action": "continue"},
        {"label": "Discard", "action": "cancel"},
    ],
}


def _workflow(gate: dict[str, object]) -> Workflow:
    return Workflow(
        workflow_id="wf:gate-draft",
        name="Reply",
        steps=[
            StepDefinition(name="draft", type="run", prompt="Write the reply"),
            StepDefinition(name="review", type="gate", gate=GateConfig.model_validate(gate)),
            StepDefinition(
                name="post", type="run", prompt="Post {{ steps.review.outputs.draft_text }}"
            ),
        ],
    )


@pytest.fixture
async def stack(tmp_path):
    database, factory = await _bootstrap_db(tmp_path)
    state = WorkflowState(
        status="running",
        current_step_index=1,
        step_outputs={
            "draft": StepOutput(summary="Drafted", outputs={"text": DRAFT}).model_dump(mode="json")
        },
    )
    async with factory() as db:
        conversation = await create_conversation(db, "user@test.com", "agent-1", "web")
        row = await create_task(
            db,
            created_by="user@test.com",
            agent_id="agent-1",
            title="Reply to review",
            status="running",
            workflow_state=state.model_dump(mode="json"),
            delivery_mode="silent",
            source_ref=conversation.conversation_id,
        )
        task_id = row.task_id
        await db.commit()
    waiter = PauseWaiter()
    service = NotificationService(
        session_factory=factory,
        pause_waiter=waiter,
        event_bus=EventBus(),
        providers=SimpleNamespace(),
    )
    engine = _build_engine()
    engine._session_factory = factory
    engine._notification_service = service
    engine._pause_waiter = waiter
    engine._cleanup_step_sessions = AsyncMock()

    async def load():
        async with factory() as db:
            return _row_to_task_model(await db.get(Task, task_id))

    async def pause(workflow: Workflow):
        task = await load()
        gate = asyncio.create_task(
            engine._handle_gate_step(task, workflow.steps[1], task.workflow_state, workflow)
        )
        for _ in range(200):
            stored = await load()
            if stored.workflow_state.pending_pause_type == "gate":
                async with factory() as db:
                    notification = await db.get(
                        NotificationRow, stored.workflow_state.pending_pause_payload["pause_id"]
                    )
                if notification is not None:
                    return task, gate, stored, notification
            await asyncio.sleep(0.01)
        raise AssertionError("gate did not pause")

    async def resolve(
        task,
        notification,
        action: str,
        draft_text: str | None = None,
        draft_sha256: str | None = None,
    ):
        shown = draft_sha256 or notification.payload["draft"]["sha256"]
        return await resolve_task_pause_action(
            task=task,
            requested_action=action,
            note="",
            pause_waiter=waiter,
            notification_service=service,
            task_queue=None,
            session_factory=factory,
            user_email="user@test.com",
            notification_id=notification.notification_id,
            expected_revision=notification.revision,
            draft_text=draft_text,
            draft_sha256=shown,
        )

    async def finish(task, gate) -> str:
        action = await asyncio.wait_for(gate, 5)
        task.workflow_state.current_step_index += 1
        await engine._persist_workflow_state(task)
        return action

    def post_text(task, workflow: Workflow) -> str:
        """What the post step's prompt renders to, from the persisted state."""
        context = engine._deterministic_render_context(
            task, task.workflow_state, workflow, workflow.steps[2]
        )
        return WorkflowRenderer().render_text("{{ steps.review.outputs.draft_text }}", context)

    yield SimpleNamespace(
        factory=factory,
        load=load,
        pause=pause,
        resolve=resolve,
        finish=finish,
        post_text=post_text,
        service=service,
        engine=engine,
    )
    await database.dispose()


@pytest.mark.asyncio
async def test_draft_gate_shows_the_rendered_draft_to_its_owner(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)

    pause = task_pending_pause_response(PauseWaiter(), stored)
    assert pause is not None and pause.draft is not None
    assert (pause.draft.text, pause.draft.format, pause.draft.editable) == (DRAFT, "markdown", True)
    assert pause.draft.sha256 == hashlib.sha256(DRAFT.encode()).hexdigest()

    async with stack.factory() as db:
        row = await db.get(Task, stored.task_id)
    item = task_work_item(row, [notification], controllable=True)
    assert item.state == "waiting_for_you"
    assert item.waiting is not None and item.waiting.draft is not None
    assert item.waiting.draft.text == DRAFT
    assert item.waiting.draft.editable is True
    reader = task_work_item(row, [notification], controllable=False)
    assert reader.waiting is not None and reader.waiting.draft is None
    gate.cancel()


@pytest.mark.asyncio
async def test_approving_unchanged_passes_the_original(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    await stack.resolve(stored, notification, "continue")
    assert await stack.finish(task, gate) == "continue"

    persisted = await stack.load()
    outputs = persisted.workflow_state.step_outputs["review"]["outputs"]
    assert outputs == {"draft_text": DRAFT, "draft_edited": False}
    assert stack.post_text(persisted, workflow) == DRAFT


@pytest.mark.asyncio
async def test_approving_an_edit_passes_exactly_the_edited_text(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    edited = "Díky! 👍\r\n\n  Upraveno ručně.  \n"
    await stack.resolve(stored, notification, "continue", draft_text=edited)
    resolution = (await stack.service.get(notification.notification_id)).resolution
    assert resolution["draft_sha256"] == hashlib.sha256(DRAFT.encode()).hexdigest()
    assert await stack.finish(task, gate) == "continue"

    persisted = await stack.load()
    outputs = persisted.workflow_state.step_outputs["review"]["outputs"]
    assert outputs == {"draft_text": edited, "draft_edited": True}
    assert stack.post_text(persisted, workflow) == edited
    assert persisted.workflow_state.pending_pause_type is None


@pytest.mark.asyncio
async def test_a_second_gate_pass_shows_the_new_draft_not_the_old_edit(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    await stack.resolve(stored, notification, "continue", draft_text="First edit")
    await stack.finish(task, gate)

    async with stack.factory() as db:
        row = await db.get(Task, task.task_id)
        state = dict(row.workflow_state)
        state["current_step_index"] = 1
        state["step_outputs"] = {
            **state["step_outputs"],
            "draft": StepOutput(summary="Redrafted", outputs={"text": "Second draft"}).model_dump(
                mode="json"
            ),
        }
        row.workflow_state = state
        await db.commit()

    task, gate, stored, notification = await stack.pause(workflow)
    assert notification.payload["draft"]["text"] == "Second draft"
    await stack.resolve(stored, notification, "continue")
    await stack.finish(task, gate)
    assert stack.post_text(await stack.load(), workflow) == "Second draft"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "text"),
    [
        ("continue", "x" * 201),  # over max_length
        ("cancel", "Edited"),  # Discard does not take an edit
    ],
)
async def test_invalid_edits_are_refused_and_leave_the_gate_open(stack, action, text):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    with pytest.raises(GateDraftError):
        await stack.resolve(stored, notification, action, draft_text=text)
    assert (await stack.service.get(notification.notification_id)).status == "pending"
    gate.cancel()


@pytest.mark.asyncio
async def test_edit_on_an_option_without_edit_is_refused(stack):
    gate_config = {**GATE, "options": [GATE["options"][1], GATE["options"][2]]}
    workflow = _workflow(gate_config)
    task, gate, stored, notification = await stack.pause(workflow)
    assert notification.payload["draft"]["editable"] is False
    with pytest.raises(GateDraftError):
        await stack.resolve(stored, notification, "continue", draft_text="Edited")
    gate.cancel()


@pytest.mark.asyncio
async def test_a_response_for_another_draft_is_a_conflict(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    stale = hashlib.sha256(b"an earlier draft").hexdigest()
    for draft_text in (None, "Edited for the earlier draft"):
        with pytest.raises(GateDraftConflict):
            await stack.resolve(stored, notification, "continue", draft_text, draft_sha256=stale)
    assert (await stack.service.get(notification.notification_id)).status == "pending"
    gate.cancel()


@pytest.mark.asyncio
async def test_an_autonomous_run_never_approves_a_draft(stack):
    workflow = _workflow(GATE)
    task = await stack.load()
    task.interaction_mode_override = "none"
    action = await stack.engine._handle_gate_step(
        task, workflow.steps[1], task.workflow_state, workflow
    )
    assert action == "continue"
    assert "review" not in task.workflow_state.step_outputs


def _staged(workflow: Workflow, stage_id: str) -> Workflow:
    steps = list(workflow.steps)
    steps[1] = steps[1].model_copy(
        update={"stage": StepStage(id=stage_id, kind="communication", label="Reply")}
    )
    return workflow.model_copy(update={"steps": steps})


async def _authorize(stack, stages: list[str], workflow: Workflow) -> None:
    record = WorkAuthorization(stages=stages, by="user@test.com", at=datetime.now(UTC))
    async with stack.factory() as db:
        row = await db.get(Task, (await stack.load()).task_id)
        row.work_authorization = bind_to_workflow(record, workflow).model_dump(mode="json")
        await db.commit()


@pytest.mark.asyncio
async def test_a_stage_authorized_at_start_sends_its_draft_without_asking(stack):
    workflow = _staged(_workflow(GATE), "reply")
    await _authorize(stack, ["reply"], workflow)
    task = await stack.load()

    action = await stack.engine._handle_gate_step(
        task, workflow.steps[1], task.workflow_state, workflow
    )

    assert action == "continue"
    task.workflow_state.current_step_index += 1
    await stack.engine._persist_workflow_state(task)
    persisted = await stack.load()
    assert persisted.workflow_state.pending_pause_type is None
    assert stack.post_text(persisted, workflow) == DRAFT
    async with stack.factory() as db:
        pauses = (await db.scalars(select(NotificationRow))).all()
    assert pauses == []
    evaluation = persisted.workflow_state.step_outputs["review"]["outputs"]
    assert evaluation["draft_text"] == DRAFT


@pytest.mark.asyncio
async def test_another_stages_authorization_still_asks(stack):
    workflow = _staged(_workflow(GATE), "reply")
    await _authorize(stack, ["investigate"], workflow)
    task, gate, stored, notification = await stack.pause(workflow)
    assert notification.payload["draft"]["text"] == DRAFT
    gate.cancel()


@pytest.mark.asyncio
async def test_an_authorization_does_not_carry_over_to_another_workflow_revision(stack):
    authorized = _staged(_workflow(GATE), "reply")
    await _authorize(stack, ["reply"], authorized)
    # A later revision reuses the stage id for a different message.
    steps = list(authorized.steps)
    steps[1] = steps[1].model_copy(update={"description": "Reply to everyone"})
    revised = authorized.model_copy(update={"steps": steps})
    task, gate, stored, notification = await stack.pause(revised)
    assert notification.payload["draft"]["text"] == DRAFT
    gate.cancel()


@pytest.mark.asyncio
async def test_an_autonomous_workflow_keeps_the_authorized_draft(stack):
    staged = _staged(_workflow(GATE), "reply")
    workflow = staged.model_copy(
        update={"interaction": staged.interaction.model_copy(update={"mode": "none"})}
    )
    await _authorize(stack, ["reply"], workflow)
    task = await stack.load()

    action = await stack.engine._handle_gate_step(
        task, workflow.steps[1], task.workflow_state, workflow
    )

    assert action == "continue"
    task.workflow_state.current_step_index += 1
    await stack.engine._persist_workflow_state(task)
    persisted = await stack.load()
    assert stack.post_text(persisted, workflow) == DRAFT
    evaluation = persisted.workflow_state.step_outputs["review"]["outputs"]
    assert evaluation["draft_text"] == DRAFT


@pytest.mark.asyncio
async def test_stale_revision_is_a_conflict(stack):
    workflow = _workflow(GATE)
    task, gate, stored, notification = await stack.pause(workflow)
    await stack.resolve(stored, notification, "continue", draft_text="Mine")
    with pytest.raises(RuntimeError):
        await stack.resolve(stored, notification, "continue", draft_text="Theirs")
    assert await stack.finish(task, gate) == "continue"
    assert stack.post_text(await stack.load(), workflow) == "Mine"


def test_gates_without_a_draft_keep_their_pinned_digest():
    # Digest of this definition before gate drafts existed (independently pinned).
    legacy = {
        "workflow_id": "wf:legacy",
        "name": "Legacy",
        "steps": [
            {"name": "work", "type": "run", "prompt": "Do it"},
            {
                "name": "approve",
                "type": "gate",
                "gate": {
                    "message": "Ship?",
                    "options": [
                        {"label": "Ship", "action": "continue", "prompt": True},
                        {"label": "Stop", "action": "cancel"},
                    ],
                },
            },
        ],
    }
    workflow = Workflow.model_validate(legacy)
    gate = workflow.model_dump(mode="json", exclude_none=True)["steps"][1]["gate"]
    assert "draft" not in gate
    assert all("edit" not in option for option in gate["options"])
    assert canonical_workflow_digest(workflow) == LEGACY_DIGEST


def test_edit_option_requires_a_draft_and_a_continue_action():
    with pytest.raises(ValueError, match="requires gate.draft"):
        GateConfig.model_validate(
            {"message": "m", "options": [{"label": "Post", "action": "continue", "edit": True}]}
        )
    with pytest.raises(ValueError, match="continue action"):
        GateConfig.model_validate(
            {**GATE, "options": [{"label": "Drop", "action": "cancel", "edit": True}]}
        )
    with pytest.raises(ValueError, match="timeout_action"):
        GateConfig.model_validate({**GATE, "timeout_action": "continue"})


LEGACY_DIGEST = "d818b2acfcb77437933798b51693cd4e025c49c86bbc283b52ba20319215cb1c"
