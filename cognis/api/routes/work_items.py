"""Work items: list tasks and agent conversations as one model, and act on them.

Every action delegates to the route that already owns it (task control,
notifications, escalations, managed conversations). See docs/specs/work-items.md.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, ValidationError

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.api.models import (
    EscalationResolveRequest,
    GateResponseRequest,
    ManagedConversationActionRequest,
    StepResponseRequest,
    TaskRetryRequest,
    WorkItemActionRequest,
    WorkItemListResponse,
    WorkItemSendRequest,
)
from cognis.api.routes.conversations import (
    managed_conversation_close,
    managed_conversation_retry,
)
from cognis.api.routes.escalations import resolve_escalation
from cognis.api.routes.notifications import ResolveRequest, resolve_notification
from cognis.api.routes.tasks import (
    _require_task,
    gate_response,
    step_response,
    task_cancel,
    task_retry,
)
from cognis.core.managed_conversations import ManagedWork
from cognis.core.management import respond_task_input
from cognis.core.question_sets import plain_text_reply_for_questions
from cognis.core.work_items import (
    WorkItem,
    WorkItemCursorError,
    WorkItemFilters,
    WorkItemTarget,
    get_work_item,
    list_work_items,
)
from cognis.core.workflow_waits import WaitResumeError, WaitResumeRequest
from cognis.models.task import WorkOriginType
from cognis.store.models import NotificationRow
from cognis.store.work_live_invalidation import read_live_work_revision

router = APIRouter(prefix="/api/v1/work-items", tags=["work-items"])

WorkItemStateFilter = Literal[
    "queued", "running", "waiting_for_you", "paused", "done", "failed", "cancelled"
]
WorkItemActionName = Literal["answer", "approve", "deny", "retry", "cancel"]


@router.get("", response_model=WorkItemListResponse)
async def work_item_list(
    request: Request,
    project_id: str | None = None,
    origin_type: WorkOriginType | None = None,
    origin_id: str | None = None,
    origin_anchor: str | None = None,
    external_key: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=512)]] | None,
        Query(max_length=100),
    ] = None,
    state: Annotated[list[WorkItemStateFilter] | None, Query()] = None,
    agent_id: str | None = None,
    include_history: bool = False,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> WorkItemListResponse:
    """List the caller's work items, newest change first."""

    user = require_current_user(request)
    filters = WorkItemFilters(
        project_id=project_id,
        origin_type=origin_type,
        origin_id=origin_id,
        origin_anchor=origin_anchor,
        external_keys=tuple(dict.fromkeys(external_key or ())),
        states=tuple(dict.fromkeys(state or ())),
        agent_id=agent_id,
        include_history=include_history,
    )
    async with request.app.state.session_factory() as session:
        # Read the watermark first so a change racing this read is refetched.
        revision = await read_live_work_revision(session, user.email)
        try:
            page = await list_work_items(
                session, user_email=user.email, filters=filters, limit=limit, cursor=cursor
            )
        except WorkItemCursorError as exc:
            raise api_exception(400, "invalid_cursor", str(exc)) from exc
    return WorkItemListResponse(items=page.items, next_cursor=page.next_cursor, revision=revision)


async def _target(request: Request, item_id: str) -> WorkItemTarget:
    user = require_current_user(request)
    async with request.app.state.session_factory() as session:
        target = await get_work_item(session, user_email=user.email, item_id=item_id)
    if target is None:
        raise api_exception(404, "not_found", "Work item not found")
    return target


@router.get("/{item_id}", response_model=WorkItem)
async def work_item_get(request: Request, item_id: str) -> WorkItem:
    """Read one work item."""

    return (await _target(request, item_id)).item


def _pending(target: WorkItemTarget, kinds: set[str]) -> NotificationRow | None:
    rows = [row for row in target.pending if row.notification_type in kinds]
    return min(rows, key=lambda row: row.created_at) if rows else None


@router.post("/{item_id}/send", response_model=WorkItem, status_code=202)
async def work_item_send(request: Request, item_id: str, payload: WorkItemSendRequest) -> WorkItem:
    """Write to the caller's work: a board conversation's agent answers in a turn; a task's
    running step takes the message at its next turn boundary, or as the answer to the
    question it waits on."""

    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    managed_work: ManagedWork = request.app.state.managed_work
    if not item_id.startswith("task:"):
        return await managed_work.send(
            user_email=user.email,
            item_id=item_id,
            text=payload.text,
            idempotency_key=payload.idempotency_key,
        )
    target = await _target(request, item_id)
    assert target.task is not None
    steered = await managed_work.steer_task(
        user_email=user.email, task_id=target.task.task_id, text=payload.text
    )
    if steered == "question":
        await _answer_shown_question(request, target, payload.text.strip())
    return (await _target(request, item_id)).item


async def _answer_shown_question(request: Request, target: WorkItemTarget, text: str) -> None:
    """Answer exactly the step question the item showed; any other state is not steerable."""
    assert target.task is not None
    question = _pending(target, {"step_question", "step_input"})
    pause = (target.task.workflow_state or {}).get("pending_pause_payload") or {}
    pause_id = question.notification_id if question is not None else pause.get("pause_id")
    try:
        await respond_task_input(
            task=await _require_task(request, target.task.task_id),
            reply=plain_text_reply_for_questions(text, _waiting_questions(target)),
            pause_waiter=request.app.state.pause_waiter,
            notification_service=getattr(request.app.state, "notification_service", None),
            task_queue=request.app.state.task_queue,
            session_factory=request.app.state.session_factory,
            user_email=target.task.created_by,
            notification_id=str(pause_id) if pause_id else None,
            expected_revision=question.revision if question is not None else None,
            human_answer=True,
        )
    except (ValueError, RuntimeError) as exc:
        # The question was answered, replaced or never existed.
        raise api_exception(409, "not_steerable", "This work takes no message now") from exc


@router.post("/{item_id}/resume", response_model=WorkItem)
async def work_item_resume(request: Request, item_id: str, payload: WaitResumeRequest) -> WorkItem:
    """End the task's wait ``(key, generation)`` with ``met`` or ``failed`` (owner only).

    Repeating a resume that already took effect returns the item unchanged.
    """

    forbid_mutation_for_viewer(request)
    user = require_current_user(request)
    target = await _target(request, item_id)
    if target.task is None:
        raise api_exception(409, "stale_wait", "Only a task waits on a key")
    if target.task.created_by != user.email:
        raise api_exception(403, "not_owner", "Only the owner of this work can resume it")
    try:
        await request.app.state.task_queue.resume_wait(
            target.task.task_id,
            key=payload.key,
            generation=payload.generation,
            outcome=payload.outcome,
            evidence=payload.evidence,
            resolved_by=f"user:{user.email}",
        )
    except WaitResumeError as exc:
        raise api_exception(exc.status, exc.code, exc.message) from exc
    return (await _target(request, item_id)).item


@router.post("/{item_id}/{action}", response_model=WorkItem)
async def work_item_action(
    request: Request,
    item_id: str,
    action: WorkItemActionName,
    payload: WorkItemActionRequest | None = None,
) -> WorkItem:
    """Run one action through the owner of the task or conversation."""

    forbid_mutation_for_viewer(request)
    target = await _target(request, item_id)
    if action not in target.item.actions:
        raise api_exception(
            409, "action_not_available", f"{action} is not available for this work item"
        )
    body = payload or WorkItemActionRequest()
    if target.task is not None:
        await _task_action(request, target, action, body)
    else:
        await _conversation_action(request, target, action, body)
    return (await _target(request, item_id)).item


def _waiting_questions(target: WorkItemTarget) -> list[dict[str, Any]]:
    """The question set the item waits on: its pending question, else the task pause."""
    pending = _pending(target, {"agent_question", "step_question", "step_input"})
    payload = pending.payload if pending is not None else None
    if payload is None and target.task is not None:
        payload = (target.task.workflow_state or {}).get("pending_pause_payload")
    questions = (payload or {}).get("questions") or []
    return [question for question in questions if isinstance(question, dict)]


def _answers(target: WorkItemTarget, body: WorkItemActionRequest) -> list[dict[str, object]]:
    """Explicit answers, or one inline answer to a single waiting question.

    The inline form names an option by its label (``option``) and/or writes text
    (``note``); the server resolves them to that question's IDs.
    """
    if body.answers:
        return [answer.model_dump(mode="json") for answer in body.answers]
    questions = _waiting_questions(target)
    if len(questions) != 1 or not (body.option or body.note):
        raise api_exception(400, "validation_error", "answers are required")
    question = questions[0]
    selected: list[str] = []
    if body.option:
        options = [o for o in question.get("options") or [] if isinstance(o, dict)]
        # The item advertises labels (``waiting.options``); a label that is not unique
        # cannot say which option the owner meant.
        matches = [o for o in options if o.get("label") == body.option]
        if len(matches) != 1:
            raise api_exception(
                409,
                "option_not_offered",
                "The question does not offer exactly one option with this label",
            )
        selected = [str(matches[0].get("id"))]
    return [
        {
            "question_id": str(question.get("id")),
            "selected_option_ids": selected,
            "custom_answer": body.note,
        }
    ]


async def _answer_agent_question(
    request: Request, question: NotificationRow, answers: list[dict[str, object]]
) -> None:
    """Answer an agent question as its owner through the question service."""
    service = request.app.state.notification_service
    user = require_current_user(request)
    try:
        answered = await service.answer_question(
            question.notification_id,
            user_email=user.email,
            conversation_id=question.conversation_id,
            expected_revision=question.revision,
            answers=answers,
        )
    except ValueError as exc:
        raise api_exception(400, "validation_error", str(exc)) from exc
    if not answered:
        raise api_exception(409, "conflict", "The question changed; read it again")


def _gate_option(target: WorkItemTarget, action: str, body: WorkItemActionRequest) -> str:
    waiting = target.item.waiting
    offered = waiting.options if waiting else []
    option = body.option or ("continue" if action == "approve" else "cancel")
    if option not in offered:
        raise api_exception(409, "option_not_offered", f"The gate does not offer {option}")
    return option


async def _task_action(
    request: Request, target: WorkItemTarget, action: str, body: WorkItemActionRequest
) -> None:
    assert target.task is not None
    task_id = target.task.task_id
    if action == "answer":
        answers = _answers(target, body)
        agent_question = _pending(target, {"agent_question"})
        if agent_question is not None:
            await _answer_agent_question(request, agent_question, answers)
            return
        try:
            reply = StepResponseRequest.model_validate({"answers": answers, "mode": body.mode})
        except ValidationError as exc:
            raise api_exception(400, "validation_error", "Invalid answers") from exc
        await step_response(request, task_id, reply)
    elif action in {"approve", "deny"}:
        escalation = _pending(target, {"escalation"})
        if escalation is not None:
            if body.draft_text is not None or body.draft_sha256 is not None:
                raise api_exception(422, "validation_error", "Only a gate takes a draft.")
            await resolve_escalation(
                request,
                escalation.notification_id,
                EscalationResolveRequest(decision=action, note=body.note),
            )
            return
        gate = _pending(target, {"gate"})
        await gate_response(
            request,
            task_id,
            GateResponseRequest(
                pause_id=gate.notification_id if gate else None,
                expected_revision=gate.revision if gate else None,
                action=_gate_option(target, action, body),
                feedback=body.note,
                draft_text=body.draft_text,
                draft_sha256=body.draft_sha256,
            ),
        )
    elif action == "retry":
        await task_retry(request, task_id, TaskRetryRequest(instruction=body.instruction))
    elif action == "cancel":
        await task_cancel(request, task_id)


async def _conversation_action(
    request: Request, target: WorkItemTarget, action: str, body: WorkItemActionRequest
) -> None:
    assert target.link is not None
    conversation_id = target.link.target_conversation_id
    if action == "answer":
        question = _pending(target, {"step_question", "agent_question"})
        if question is None:
            raise api_exception(409, "action_not_available", "No pending question")
        if question.notification_type == "step_question":
            await resolve_notification(
                request,
                question.notification_id,
                ResolveRequest(
                    decision="continue",
                    response_payload={"mode": body.mode, "answers": _answers(target, body)},
                ),
            )
            return
        # The question waits on the controller chat; the owner answers in its place.
        await _answer_agent_question(request, question, _answers(target, body))
    elif action in {"approve", "deny"}:
        escalation = _pending(target, {"escalation"})
        if escalation is None:
            raise api_exception(409, "action_not_available", "No pending approval")
        await resolve_escalation(
            request,
            escalation.notification_id,
            EscalationResolveRequest(decision=action, note=body.note),
        )
    elif action == "retry":
        await managed_conversation_retry(
            request, conversation_id, ManagedConversationActionRequest()
        )
    elif action == "cancel":
        # Close interrupts the running turn first, then closes the conversation.
        await managed_conversation_close(
            request,
            conversation_id,
            ManagedConversationActionRequest(reason=body.note or "Cancelled from work items"),
        )
