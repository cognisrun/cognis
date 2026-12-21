"""Work items: one read model over tasks and managed agent conversations.

Computed on read from ``tasks`` and ``managed_conversation_links`` (no table of
its own). Each item keeps its owner: actions go to the task queue and managed
conversation services. Contract: docs/specs/work-items.md.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.project_access import can_read_task, resolve_project_role_by_id, role_satisfies
from cognis.models.task import WorkExternal, WorkOriginType, work_external_of, work_origin_of
from cognis.store.models import (
    Conversation,
    DeliverableActionRun,
    DeliverableRow,
    ManagedConversationLink,
    NotificationRow,
    PackageConfigurationRow,
    Schedule,
    Session,
    Task,
)
from cognis.store.queries import get_deliverable_lineage_head, task_work_link_conditions

WorkItemState = Literal[
    "queued", "running", "waiting_for_you", "paused", "done", "failed", "cancelled"
]
WorkItemAction = Literal["answer", "approve", "deny", "retry", "cancel", "open", "send"]
WaitingKind = Literal["question", "gate", "approval", "credential"]

WORK_ITEM_STATES: tuple[str, ...] = (
    "queued",
    "running",
    "waiting_for_you",
    "paused",
    "done",
    "failed",
    "cancelled",
)
# Pending prompts a person resolves, by the waiting kind they show as.
_WAITING_KIND: dict[str, WaitingKind] = {
    "gate": "gate",
    "step_question": "question",
    "agent_question": "question",
    "escalation": "approval",
    "credential_request": "credential",
    "auth_challenge": "credential",
}
_PAUSE_WAITING_KIND: dict[str, WaitingKind] = {
    "gate": "gate",
    "step_input": "question",
    "agent_question": "question",
    "credential_request": "credential",
    "auth_challenge": "credential",
}
# A draft task was created and never started: it is not work, so no state maps it.
_TASK_STATE: dict[str, WorkItemState] = {
    "queued": "queued",
    "ready": "queued",
    "running": "running",
    "paused": "paused",
    "completed": "done",
    "failed": "failed",
    "cancelled": "cancelled",
}
_TASK_ACTIVE = frozenset({"queued", "ready", "running", "paused"})
_MAX_SCAN = 2000
#: A failure stays in the work view this long after it happened.
FAILED_WORK_WINDOW = timedelta(hours=24)


class WorkItemOrigin(BaseModel):
    """Where the work started; ``label`` is a display name readable by the caller."""

    type: WorkOriginType
    id: str | None = None
    label: str | None = None
    anchor: str | None = None


class WorkItemWaiting(BaseModel):
    """What the work waits for from a person."""

    kind: WaitingKind
    prompt: str | None = None
    options: list[str] = Field(default_factory=list)
    since: datetime | None = None


class WorkItemStep(BaseModel):
    """Current workflow step; ``index`` is 1-based."""

    name: str
    index: int
    count: int


class WorkItemResult(BaseModel):
    """Latest result of the work."""

    summary: str | None = None
    deliverable_id: str | None = None
    at: datetime | None = None


class WorkItemFailure(BaseModel):
    """Why the work failed."""

    reason: str | None = None
    at: datetime | None = None


class WorkItem(BaseModel):
    """One task or managed agent conversation, as every surface shows it."""

    id: str
    kind: Literal["task", "conversation"]
    title: str
    agent_id: str | None = None
    project_id: str | None = None
    origin: WorkItemOrigin | None = None
    external: WorkExternal | None = None
    state: WorkItemState
    waiting: WorkItemWaiting | None = None
    step: WorkItemStep | None = None
    last_result: WorkItemResult | None = None
    failure: WorkItemFailure | None = None
    open_url: str
    started_at: datetime | None = None
    updated_at: datetime
    actions: list[WorkItemAction] = Field(default_factory=list)


class WorkItemPage(BaseModel):
    """One page of work items, newest change first."""

    items: list[WorkItem]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class WorkItemFilters:
    """Filters shared by the REST list and the ``list_work_items`` tool."""

    project_id: str | None = None
    origin_type: str | None = None
    origin_id: str | None = None
    origin_anchor: str | None = None
    external_key: str | None = None
    #: Only items in one of these states; empty means every state.
    states: tuple[str, ...] = ()
    agent_id: str | None = None


class WorkItemCursorError(ValueError):
    """The cursor is not one this list produced."""


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _encode_cursor(updated_at: datetime, item_id: str) -> str:
    raw = json.dumps([updated_at.isoformat(), item_id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        stamp, item_id = json.loads(raw)
        parsed = _utc(datetime.fromisoformat(stamp))
    except (binascii.Error, ValueError, TypeError) as exc:
        raise WorkItemCursorError("Invalid cursor") from exc
    if parsed is None or not isinstance(item_id, str):
        raise WorkItemCursorError("Invalid cursor")
    return parsed, item_id


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _waiting_from_notification(row: NotificationRow) -> WorkItemWaiting:
    kind = _WAITING_KIND[row.notification_type]
    payload = row.payload or {}
    prompt: str | None
    options: list[str] = []
    if kind == "gate":
        prompt = _text(payload.get("message"))
        options = [
            str(option["action"])
            for option in payload.get("options") or []
            if isinstance(option, dict) and option.get("action")
        ]
    elif kind == "question":
        questions = [q for q in payload.get("questions") or [] if isinstance(q, dict)]
        prompt = "\n".join(text for q in questions if (text := _text(q.get("question")))) or None
        if len(questions) == 1:
            options = [
                str(option.get("label") or option.get("id"))
                for option in questions[0].get("options") or []
                if isinstance(option, dict) and (option.get("label") or option.get("id"))
            ]
    elif kind == "approval":
        prompt = _text(payload.get("tool_name"))
        options = ["approve", "deny"]
    else:
        prompt = _text(payload.get("label")) or _text(payload.get("message"))
    return WorkItemWaiting(kind=kind, prompt=prompt, options=options, since=_utc(row.created_at))


def _first_waiting(pending: Sequence[NotificationRow]) -> NotificationRow | None:
    return min(pending, key=lambda row: _utc(row.created_at) or datetime.min.replace(tzinfo=UTC))


def task_work_item(
    row: Task,
    pending: Sequence[NotificationRow] = (),
    *,
    controllable: bool,
    origin_label: str | None = None,
) -> WorkItem:
    """Project one task row (state mapping in docs/specs/work-items.md)."""

    state = _TASK_STATE.get(row.status, "queued")
    workflow_state = row.workflow_state or {}
    pause_type = workflow_state.get("pending_pause_type") if row.status == "paused" else None
    escalations = [n for n in pending if n.notification_type == "escalation"]
    waiting: WorkItemWaiting | None = None
    if row.status in {"running", "paused"} and (pause_type in _PAUSE_WAITING_KIND or escalations):
        state = "waiting_for_you"
        prompts = [n for n in pending if n.notification_type in _WAITING_KIND]
        first = _first_waiting(prompts) if prompts else None
        if first is not None:
            waiting = _waiting_from_notification(first)
        elif isinstance(pause_type, str):
            payload = workflow_state.get("pending_pause_payload") or {}
            waiting = WorkItemWaiting(
                kind=_PAUSE_WAITING_KIND[pause_type],
                prompt=_text(payload.get("message")),
                options=[
                    str(o["action"])
                    for o in payload.get("options") or []
                    if isinstance(o, dict) and o.get("action")
                ]
                if pause_type == "gate"
                else [],
                since=_utc(row.updated_at),
            )

    step: WorkItemStep | None = None
    definition = workflow_state.get("effective_workflow_definition") or {}
    steps = definition.get("steps") if isinstance(definition, dict) else None
    index = workflow_state.get("current_step_index")
    if isinstance(steps, list) and isinstance(index, int) and 0 <= index < len(steps):
        current = steps[index]
        if isinstance(current, dict) and current.get("name"):
            step = WorkItemStep(name=str(current["name"]), index=index + 1, count=len(steps))

    data = row.result_data or {}
    last_result: WorkItemResult | None = None
    failure: WorkItemFailure | None = None
    if row.status == "failed":
        failure = WorkItemFailure(
            reason=_text(data.get("failure_reason"))
            or _text(data.get("error"))
            or _text(row.result_summary),
            at=_utc(row.completed_at or row.updated_at),
        )
    elif row.result_summary or data.get("final_deliverable_id"):
        last_result = WorkItemResult(
            summary=row.result_summary,
            deliverable_id=_text(data.get("final_deliverable_id")),
            at=_utc(row.completed_at or row.updated_at),
        )

    if waiting is not None and not controllable:
        # Project readers see that the work waits, never the owner's prompt.
        waiting = WorkItemWaiting(kind=waiting.kind, since=waiting.since)

    actions: list[WorkItemAction] = ["open"]
    if controllable:
        kind = waiting.kind if waiting else None
        answerable = pause_type == "step_input" or any(
            n.notification_type in {"step_question", "agent_question"} for n in pending
        )
        if state == "waiting_for_you" and kind == "question" and answerable:
            actions.append("answer")
        if state == "waiting_for_you" and kind in {"gate", "approval"}:
            actions += ["approve", "deny"]
        if row.status == "failed":
            actions.append("retry")
        if row.status in _TASK_ACTIVE:
            actions.append("cancel")
        actions.append("send")

    origin = work_origin_of(row)
    return WorkItem(
        id=f"task:{row.task_id}",
        kind="task",
        title=row.title,
        agent_id=row.agent_id,
        project_id=row.project_id,
        origin=WorkItemOrigin(**origin.model_dump(), label=origin_label) if origin else None,
        external=work_external_of(row),
        state=state,
        waiting=waiting,
        step=step,
        last_result=last_result,
        failure=failure,
        open_url=f"/tasks/{row.task_id}",
        started_at=_utc(row.started_at),
        updated_at=_utc(row.updated_at) or datetime.now(UTC),
        actions=actions,
    )


def conversation_work_item(
    link: ManagedConversationLink,
    pending: Sequence[NotificationRow] = (),
    *,
    project_id: str | None = None,
    controllable: bool,
    origin_label: str | None = None,
) -> WorkItem:
    """Project one managed conversation link (state mapping in docs/specs/work-items.md)."""

    metadata = link.control_metadata or {}
    conversation_open = link.conversation_state == "open"
    turn = link.turn_state
    waiting: WorkItemWaiting | None = None
    prompts = [n for n in pending if n.notification_type in _WAITING_KIND]
    state: WorkItemState
    if link.conversation_state == "closed" and (
        turn == "interrupted" or metadata.get("cancelled_by_user")
    ):
        state = "cancelled"
    elif not conversation_open:
        state = "done"
    elif prompts:
        state = "waiting_for_you"
        waiting = _waiting_from_notification(_first_waiting(prompts))  # type: ignore[arg-type]
    elif turn == "queued":
        state = "queued"
    elif turn == "running":
        state = "running"
    elif turn == "waiting_controller":
        state = "paused"
    elif turn == "interrupted" and metadata.get("cancelled_by_user"):
        state = "cancelled"
    elif turn in {"failed", "interrupted"}:
        state = "failed"
    else:
        # Turn completed and idle: done, and the conversation can continue.
        state = "done"

    failure = (
        WorkItemFailure(reason=link.last_error, at=_utc(link.updated_at))
        if state == "failed"
        else None
    )
    last_result = (
        WorkItemResult(summary=link.last_result_summary, at=_utc(link.completed_at))
        if link.last_result_summary
        else None
    )
    actions: list[WorkItemAction] = ["open"]
    if controllable:
        channel = link.kind == "channel"
        kind = waiting.kind if waiting else None
        if not channel and kind == "question":
            actions.append("answer")
        if not channel and kind == "approval":
            actions += ["approve", "deny"]
        if not channel and conversation_open and turn in {"failed", "interrupted"}:
            actions.append("retry")
        if conversation_open:
            actions += ["cancel", "send"]
    return WorkItem(
        id=f"conv:{link.link_id}",
        kind="conversation",
        title=link.title or "Agent work",
        agent_id=link.target_agent_id,
        project_id=project_id,
        origin=WorkItemOrigin(type="chat", id=link.controller_conversation_id, label=origin_label),
        external=work_external_of(link),
        state=state,
        waiting=waiting,
        last_result=last_result,
        failure=failure,
        open_url=f"/chat/{link.target_conversation_id}",
        started_at=_utc(link.created_at),
        updated_at=_utc(link.updated_at) or datetime.now(UTC),
        actions=actions,
    )


async def _pending_for_tasks(
    db: AsyncSession, user_email: str, task_ids: Iterable[str]
) -> dict[str, list[NotificationRow]]:
    ids = list(task_ids)
    pending: dict[str, list[NotificationRow]] = {}
    if not ids:
        return pending
    rows = await db.scalars(
        select(NotificationRow).where(
            NotificationRow.task_id.in_(ids),
            NotificationRow.user_email == user_email,
            NotificationRow.status == "pending",
            NotificationRow.notification_type.in_(tuple(_WAITING_KIND)),
        )
    )
    for row in rows:
        pending.setdefault(str(row.task_id), []).append(row)
    return pending


async def _pending_for_links(
    db: AsyncSession, user_email: str, links: Sequence[ManagedConversationLink]
) -> dict[str, list[NotificationRow]]:
    """Pending prompts raised in each child conversation's sessions."""

    by_conversation = {link.target_conversation_id: link.link_id for link in links}
    pending: dict[str, list[NotificationRow]] = {}
    if not by_conversation:
        return pending
    sessions = await db.execute(
        select(Session.session_id, Session.conversation_id).where(
            Session.conversation_id.in_(list(by_conversation))
        )
    )
    session_owner = {sid: by_conversation[cid] for sid, cid in sessions.all()}
    if not session_owner:
        return pending
    rows = await db.scalars(
        select(NotificationRow).where(
            NotificationRow.session_id.in_(list(session_owner)),
            NotificationRow.user_email == user_email,
            NotificationRow.status == "pending",
            NotificationRow.notification_type.in_(tuple(_WAITING_KIND)),
        )
    )
    for row in rows:
        pending.setdefault(session_owner[str(row.session_id)], []).append(row)
    return pending


async def origin_labels(
    db: AsyncSession, user_email: str, origins: Iterable[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """Display names for origins the caller owns; others stay unlabeled."""

    wanted: dict[str, set[str]] = {}
    for kind, origin_id in origins:
        wanted.setdefault(kind, set()).add(origin_id)
    labels: dict[tuple[str, str], str] = {}
    queries: list[tuple[str, Any]] = []
    if ids := wanted.get("chat"):
        queries.append(
            (
                "chat",
                select(Conversation.conversation_id, Conversation.title).where(
                    Conversation.conversation_id.in_(ids), Conversation.user_email == user_email
                ),
            )
        )
    if ids := wanted.get("task"):
        queries.append(
            (
                "task",
                select(Task.task_id, Task.title).where(
                    Task.task_id.in_(ids), Task.created_by == user_email
                ),
            )
        )
    if ids := wanted.get("schedule"):
        queries.append(
            (
                "schedule",
                select(Schedule.schedule_id, Schedule.name).where(
                    Schedule.schedule_id.in_(ids), Schedule.created_by == user_email
                ),
            )
        )
    if ids := wanted.get("app"):
        queries.append(
            (
                "app",
                select(
                    PackageConfigurationRow.configuration_id, PackageConfigurationRow.title
                ).where(
                    PackageConfigurationRow.configuration_id.in_(ids),
                    PackageConfigurationRow.owner_email == user_email,
                ),
            )
        )
    if ids := wanted.get("document"):
        queries.append(
            (
                "document",
                select(DeliverableRow.lineage_id, DeliverableRow.title)
                .where(
                    DeliverableRow.lineage_id.in_(ids),
                    DeliverableRow.owner_email == user_email,
                )
                .order_by(DeliverableRow.created_at.asc()),
            )
        )
    for kind, statement in queries:
        for origin_id, title in (await db.execute(statement)).all():
            if origin_id and title:
                labels[(kind, str(origin_id))] = str(title)
    return labels


def _order(candidate: tuple[datetime, str, Any]) -> tuple[float, str]:
    """Sort key: newest change first, then item ID."""
    return (-candidate[0].timestamp(), candidate[1])


def _keyset(column_updated: Any, column_id: Any, prefix: str, cursor: tuple[datetime, str]) -> Any:
    stamp, item_id = cursor
    if item_id.startswith(prefix):
        tie = column_id > item_id.removeprefix(prefix)
    else:
        # Ties order by the full item ID, so whole sources sort before or after.
        tie = true() if prefix > item_id else false()
    return or_(column_updated < stamp, (column_updated == stamp) & tie)


async def _is_superseded(db: AsyncSession, task: Task, failed_at: datetime) -> bool:
    """Whether a later run replaced a failed task: the same schedule or origin finished
    successfully after the failure, or a retry of the work started after it."""

    # A schedule's next fire, or a retry clone, replaces the failure only when it succeeded or is
    # under way. Work started from a place in a document (an action's button) has its newest
    # task only: any later task of the same origin and anchor replaces it, whatever its outcome.
    finished_after = and_(Task.status == "completed", Task.completed_at > failed_at)
    same_work: list[Any] = []
    if task.source_type == "scheduler" and task.source_ref:
        same_work.append(and_(Task.source_type == "scheduler", Task.source_ref == task.source_ref))
    # Chat work has no anchor: a later task from the same chat is not the same work.
    if task.origin_type and task.origin_id and (task.origin_type != "chat" or task.origin_anchor):
        same_work.append(
            and_(
                Task.origin_type == task.origin_type,
                Task.origin_id == task.origin_id,
                Task.origin_anchor.is_not_distinct_from(task.origin_anchor),
            )
        )
    if not same_work:
        return False
    anchored = bool(task.origin_anchor)
    later = or_(
        finished_after,
        # A retry is a rerun clone; a schedule fire has ``scheduled_for``.
        and_(
            Task.created_at > failed_at,
            Task.scheduled_for.is_(None),
            Task.status.in_((*_TASK_ACTIVE, "completed", *(("failed",) if anchored else ()))),
        ),
    )
    found = await db.scalar(
        select(Task.task_id)
        .where(
            Task.created_by == task.created_by,
            Task.task_id != task.task_id,
            or_(*same_work),
            later,
        )
        .limit(1)
    )
    return found is not None


async def _shows_as_failed(db: AsyncSession, row: Any, now: datetime) -> bool:
    """The failed-work rule: failed within 24 h, not superseded, not cancelled by the user.

    The time is the failure time (``completed_at``), never ``updated_at``, which later
    bookkeeping bumps. Task rows stay failed; only this view drops them.
    """

    if isinstance(row, Task):
        failed_at = _utc(row.completed_at)
        if failed_at is None or now - failed_at > FAILED_WORK_WINDOW:
            return False
        # A task that settled silently (a document action its own document refused) is no work.
        if row.applied_completion_mode == "silent":
            return False
        # A failed press made against an older revision of its document is history: the document
        # moved on (often because it was fixed), so the failure is no work now.
        if row.source_type == "deliverable_action":
            run = await db.scalar(
                select(DeliverableActionRun).where(DeliverableActionRun.task_id == row.task_id)
            )
            head = await get_deliverable_lineage_head(db, run.lineage_id) if run else None
            if run is not None and head is not None and head.deliverable_id != run.deliverable_id:
                return False
        return not await _is_superseded(db, row, failed_at)
    link = row[0]
    if (link.control_metadata or {}).get("cancelled_by_user"):
        return False
    # A link has no separate failure stamp: ``completed_at`` when set, else its last change.
    failed_at = _utc(link.completed_at or link.updated_at)
    return failed_at is not None and now - failed_at <= FAILED_WORK_WINDOW


def _task_state_conditions(states: tuple[str, ...], now: datetime) -> list[Any]:
    """SQL that keeps every task row ``task_work_item`` could list in one of ``states``.

    The rows it leaves out would only be projected to be filtered out below, so a list
    of active work reads that work instead of the owner's whole task history.
    """
    if not states:
        return []
    possible = {
        status
        for status, state in _TASK_STATE.items()
        if state in states or ("waiting_for_you" in states and status in {"running", "paused"})
    }
    conditions: list[Any] = []
    # A status outside the mapping lists as queued, so only mapped ones are left out.
    if excluded := set(_TASK_STATE) - possible:
        conditions.append(Task.status.not_in(sorted(excluded)))
    if "failed" in possible:
        # Only a recent failure lists as failed (``_shows_as_failed``).
        conditions.append(
            or_(Task.status != "failed", Task.completed_at >= now - FAILED_WORK_WINDOW)
        )
    return conditions


async def list_work_items(
    db: AsyncSession,
    *,
    user_email: str,
    filters: WorkItemFilters,
    limit: int = 50,
    cursor: str | None = None,
) -> WorkItemPage:
    """List the work items the caller may see, newest change first.

    Without ``project_id`` the list holds the caller's own tasks and agent
    conversations. With it, the caller needs view access to the project and
    also sees the project-visible tasks other members started there. A failed
    item is listed only while it counts as recent failure (``_shows_as_failed``).
    """

    for state in filters.states:
        if state not in WORK_ITEM_STATES:
            raise ValueError(f"Unknown work item state: {state}")
    position = _decode_cursor(cursor) if cursor else None
    project_reader = False
    if filters.project_id:
        _project, resolution = await resolve_project_role_by_id(db, filters.project_id, user_email)
        project_reader = role_satisfies(resolution.role, "view")

    task_conditions: list[Any] = task_work_link_conditions(
        origin_type=filters.origin_type,
        origin_id=filters.origin_id,
        origin_anchor=filters.origin_anchor,
        external_key=filters.external_key,
    )
    task_conditions.append(Task.status != "draft")
    if filters.project_id:
        task_conditions.append(Task.project_id == filters.project_id)
        task_conditions.append(
            or_(Task.created_by == user_email, Task.visibility == "project")
            if project_reader
            else Task.created_by == user_email
        )
    else:
        task_conditions.append(Task.created_by == user_email)
    if filters.agent_id:
        task_conditions.append(Task.agent_id == filters.agent_id)
    now = datetime.now(UTC)
    task_conditions += _task_state_conditions(filters.states, now)
    # Links have no anchor or non-chat origin; such filters select tasks only.
    include_links = not filters.origin_anchor and filters.origin_type in {None, "chat"}
    link_conditions: list[Any] = [
        ManagedConversationLink.user_email == user_email,
        Conversation.status != "deleted",
    ]
    if filters.states and not {"done", "cancelled"} & set(filters.states):
        # A closed conversation lists as done or cancelled.
        link_conditions.append(ManagedConversationLink.conversation_state == "open")
    if filters.origin_id:
        link_conditions.append(
            ManagedConversationLink.controller_conversation_id == filters.origin_id
        )
    if filters.external_key:
        link_conditions.append(ManagedConversationLink.external_key == filters.external_key)
    if filters.agent_id:
        link_conditions.append(ManagedConversationLink.target_agent_id == filters.agent_id)
    if filters.project_id:
        link_conditions.append(Conversation.project_id == filters.project_id)

    batch = max(limit, 50)
    collected: list[WorkItem] = []
    scanned = 0
    last_key: tuple[datetime, str] | None = position
    exhausted = False
    while len(collected) <= limit and scanned < _MAX_SCAN:
        task_query = select(Task).where(*task_conditions)
        link_query = (
            select(ManagedConversationLink, Conversation.project_id)
            .join(
                Conversation,
                Conversation.conversation_id == ManagedConversationLink.target_conversation_id,
            )
            .where(*link_conditions)
        )
        if last_key is not None:
            task_query = task_query.where(_keyset(Task.updated_at, Task.task_id, "task:", last_key))
            link_query = link_query.where(
                _keyset(
                    ManagedConversationLink.updated_at,
                    ManagedConversationLink.link_id,
                    "conv:",
                    last_key,
                )
            )
        tasks = list(
            await db.scalars(
                task_query.order_by(Task.updated_at.desc(), Task.task_id.asc()).limit(batch)
            )
        )
        links = (
            list(
                (
                    await db.execute(
                        link_query.order_by(
                            ManagedConversationLink.updated_at.desc(),
                            ManagedConversationLink.link_id.asc(),
                        ).limit(batch)
                    )
                ).all()
            )
            if include_links
            else []
        )
        candidates: list[tuple[datetime, str, Any]] = [
            (_utc(row.updated_at) or datetime.min.replace(tzinfo=UTC), f"task:{row.task_id}", row)
            for row in tasks
        ] + [
            (
                _utc(link.updated_at) or datetime.min.replace(tzinfo=UTC),
                f"conv:{link.link_id}",
                (link, project_id),
            )
            for link, project_id in links
        ]
        candidates.sort(key=_order)
        # A full batch may hide older rows, so only candidates up to the last row
        # of every full batch are in their final order.
        full_tails = [
            _order(c)
            for c, full in (
                (
                    next((c for c in reversed(candidates) if c[1].startswith("task:")), None),
                    len(tasks) == batch,
                ),
                (
                    next((c for c in reversed(candidates) if c[1].startswith("conv:")), None),
                    len(links) == batch,
                ),
            )
            if full and c is not None
        ]
        if full_tails:
            bound = min(full_tails)
            candidates = [c for c in candidates if _order(c) <= bound]
        else:
            exhausted = True
        if not candidates:
            break
        page = await _project_rows(db, user_email, [c[2] for c in candidates])
        for (stamp, item_id, row), item in zip(candidates, page, strict=True):
            scanned += 1
            last_key = (stamp, item_id)
            if filters.states and item.state not in filters.states:
                continue
            if item.state == "failed" and not await _shows_as_failed(db, row, now):
                continue
            collected.append(item)
            if len(collected) > limit:
                break
        if exhausted:
            break
    items = collected[:limit]
    next_cursor: str | None = None
    if len(collected) > limit:
        tail = items[-1]
        next_cursor = _encode_cursor(tail.updated_at, tail.id)
    elif not exhausted and last_key is not None:
        # Scan budget reached: continue after the last row looked at.
        next_cursor = _encode_cursor(*last_key)
    return WorkItemPage(items=items, next_cursor=next_cursor)


async def _project_rows(db: AsyncSession, user_email: str, rows: Sequence[Any]) -> list[WorkItem]:
    tasks = [row for row in rows if isinstance(row, Task)]
    links = [row[0] for row in rows if isinstance(row, tuple)]
    task_pending = await _pending_for_tasks(db, user_email, (row.task_id for row in tasks))
    link_pending = await _pending_for_links(db, user_email, links)
    labels = await origin_labels(
        db,
        user_email,
        [
            *(
                (row.origin_type, row.origin_id)
                for row in tasks
                if row.origin_type and row.origin_id
            ),
            *(("chat", link.controller_conversation_id) for link in links),
        ],
    )
    items: list[WorkItem] = []
    for row in rows:
        if isinstance(row, Task):
            items.append(
                task_work_item(
                    row,
                    task_pending.get(row.task_id, ()),
                    controllable=row.created_by == user_email,
                    origin_label=labels.get((str(row.origin_type), str(row.origin_id))),
                )
            )
        else:
            link, project_id = row
            items.append(
                conversation_work_item(
                    link,
                    link_pending.get(link.link_id, ()),
                    project_id=project_id,
                    controllable=link.user_email == user_email,
                    origin_label=labels.get(("chat", link.controller_conversation_id)),
                )
            )
    return items


@dataclass(frozen=True, slots=True)
class WorkItemTarget:
    """A work item the caller may read, with its source row and pending prompts."""

    item: WorkItem
    task: Task | None = None
    link: ManagedConversationLink | None = None
    pending: tuple[NotificationRow, ...] = ()


async def get_work_item(
    db: AsyncSession, *, user_email: str, item_id: str
) -> WorkItemTarget | None:
    """Resolve one item; ``None`` both when it does not exist and when it is not visible."""

    kind, _, source_id = item_id.partition(":")
    if kind == "task" and source_id:
        task = await db.get(Task, source_id)
        if task is None or task.status == "draft" or not await can_read_task(db, task, user_email):
            return None
        pending = (await _pending_for_tasks(db, user_email, [task.task_id])).get(task.task_id, [])
        (item,) = await _project_rows(db, user_email, [task])
        return WorkItemTarget(item=item, task=task, pending=tuple(pending))
    if kind == "conv" and source_id:
        link = await db.get(ManagedConversationLink, source_id)
        if link is None or link.user_email != user_email:
            return None
        child = (
            await db.execute(
                select(Conversation.project_id).where(
                    Conversation.conversation_id == link.target_conversation_id,
                    Conversation.status != "deleted",
                )
            )
        ).first()
        if child is None:
            return None
        project_id = child[0]
        pending = (await _pending_for_links(db, user_email, [link])).get(link.link_id, [])
        (item,) = await _project_rows(db, user_email, [(link, project_id)])
        return WorkItemTarget(item=item, link=link, pending=tuple(pending))
    return None
