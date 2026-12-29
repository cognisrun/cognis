"""How far an agent's follow-up turn about a background outcome has got.

A failed task or schedule whose completion policy is not direct is handled by
its agent in a follow-up turn. The durable follow-up intent and the direct turn
it admitted say whether that agent is still on it, so other surfaces (the work
view, a channel's grace notice) neither alert the person meanwhile nor stay
quiet once the agent could not get to it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.direct_turns import DirectTurnStatus
from cognis.store.models import DirectTurnRequestRow, FollowUpIntentRow, Schedule, Task

AgentFollowUpState = Literal["pending", "running", "done", "failed"]

#: Every intent status; listed so lookups use the (status, updated_at) index.
_INTENT_STATUSES = ("pending", "processing", "admitted", "submitted", "failed")
_WAITING_INTENT = frozenset({"pending", "processing", "admitted"})
_RUNNING_TURN = frozenset(
    {
        DirectTurnStatus.QUEUED.value,
        DirectTurnStatus.CLAIMED.value,
        DirectTurnStatus.RUNNING.value,
        DirectTurnStatus.ABSORBING.value,
        DirectTurnStatus.RECOVERABLE.value,
    }
)
_FAILED_TURN = frozenset(
    {
        DirectTurnStatus.FAILED.value,
        DirectTurnStatus.CANCELLED.value,
        DirectTurnStatus.AMBIGUOUS.value,
    }
)


async def intent_state(
    db: AsyncSession, intent: FollowUpIntentRow, *, user_email: str
) -> AgentFollowUpState:
    """The state of one follow-up: waiting for its turn, in it, or finished."""

    if intent.status in _WAITING_INTENT:
        return "pending"
    if intent.status == "failed":
        return "failed"
    state = await keyed_turn_state(
        db,
        scope=f"direct:{intent.conversation_id}:{user_email}:system",
        key=f"follow-up:{intent.follow_up_id}",
    )
    return "done" if state is None else state


async def keyed_turn_state(db: AsyncSession, *, scope: str, key: str) -> AgentFollowUpState | None:
    """The state of the turn admitted under an idempotency key; None when there is none."""

    turn = await db.scalar(
        select(DirectTurnRequestRow).where(
            DirectTurnRequestRow.idempotency_scope == scope,
            DirectTurnRequestRow.idempotency_key == key,
        )
    )
    if turn is None:
        return None
    if turn.status == DirectTurnStatus.ABSORBED.value:
        # Another turn took this follow-up in; that turn decides.
        turn = await db.scalar(
            select(DirectTurnRequestRow).where(
                DirectTurnRequestRow.turn_id == turn.absorbed_by_turn_id
            )
        )
    if turn is None:
        return "done"
    if turn.status in _RUNNING_TURN:
        return "running"
    if turn.status in _FAILED_TURN:
        return "failed"
    return "done"


async def failure_follow_up_state_for_delivery(
    db: AsyncSession,
    *,
    conversation_id: str,
    delivery_id: str,
    follow_up_id: str | None,
    user_email: str,
) -> AgentFollowUpState | None:
    """The failure follow-up that owns a channel grace delivery, if one does."""

    owns = FollowUpIntentRow.event_payload["delivery_id"].as_string() == delivery_id
    if follow_up_id is not None:
        owns = or_(owns, FollowUpIntentRow.follow_up_id == follow_up_id)
    intent = await db.scalar(
        select(FollowUpIntentRow)
        .where(
            FollowUpIntentRow.conversation_id == conversation_id,
            owns,
            FollowUpIntentRow.event_payload["follow_up"]["status"].as_string() == "failed",
        )
        .order_by(FollowUpIntentRow.created_at.desc())
        .limit(1)
    )
    if intent is None:
        return None
    return await intent_state(db, intent, user_email=user_email)


async def _last_success(db: AsyncSession, schedule_id: str) -> datetime | None:
    """When the schedule last completed a run: the end of its previous incident."""

    last: datetime | None = await db.scalar(
        select(func.max(Task.completed_at)).where(
            Task.source_type == "scheduler",
            Task.source_ref == schedule_id,
            Task.status == "completed",
        )
    )
    return last


def _about_schedule(schedule_id: str) -> Any:
    """Failure follow-ups of a schedule: a failed fire's task, or a task-less failure."""

    follow_up = FollowUpIntentRow.event_payload["follow_up"]
    return or_(
        and_(
            follow_up["source_type"].as_string() == "scheduler",
            follow_up["outcome_context"]["source_ref"].as_string() == schedule_id,
        ),
        follow_up["metadata"]["schedule_id"].as_string() == schedule_id,
    )


async def schedule_incident_handled(
    db: AsyncSession, schedule_id: str, *, failed_task_id: str | None
) -> bool:
    """Whether a schedule failure belongs to an incident its agent already has.

    An incident is a schedule's failure streak: it starts with the first failure
    after a success, or after the person turned the schedule back on, and ends
    with the next success (``schedule_recovered``). Its first failure gets the
    agent turn; the agent fixes, re-runs or asks, and a schedule that keeps
    failing switches itself off and tells the person.

    A failure is handled only when the streak is open (the schedule counts an
    earlier failure; a failed fire's task, ``failed_task_id``, is counted once
    its schedule settles it, a task-less failure before it is published) and a
    durable failure follow-up of the schedule from after its last success
    is waiting, running or done. Deciding from that intent rather than from the
    count alone means a failure is never skipped for a turn that was not
    recorded or could not run: two failures finishing at once on different
    replicas can at worst both get a turn, never neither.
    """

    schedule = await db.get(Schedule, schedule_id)
    if schedule is None:
        return False
    streak = int(schedule.consecutive_errors or 0) + int(schedule.consecutive_check_errors or 0)
    counted_self = failed_task_id is None or schedule.last_terminal_task_id == failed_task_id
    if streak - int(counted_self) <= 0:
        return False
    last_success = await _last_success(db, schedule_id)
    query = (
        select(FollowUpIntentRow)
        .where(
            FollowUpIntentRow.status.in_(_INTENT_STATUSES),
            FollowUpIntentRow.status != "failed",
            FollowUpIntentRow.event_payload["follow_up"]["status"].as_string() == "failed",
            _about_schedule(schedule_id),
        )
        .order_by(FollowUpIntentRow.created_at.desc())
        .limit(5)
    )
    if last_success is not None:
        query = query.where(FollowUpIntentRow.created_at > last_success)
    for intent in (await db.scalars(query)).all():
        if await intent_state(db, intent, user_email=schedule.created_by) != "failed":
            return True
    return False


async def follow_up_state_for_task(
    db: AsyncSession, task: Any, *, since: datetime
) -> AgentFollowUpState | None:
    """The newest agent follow-up about a failed task, or its schedule's incident.

    Only one failure per schedule incident gets a turn, so a later failed fire
    of the same schedule is covered by the incident's follow-up.
    """

    follow_up = FollowUpIntentRow.event_payload["follow_up"]
    about = follow_up["task_id"].as_string() == task.task_id
    if task.source_type == "scheduler" and task.source_ref:
        about = or_(about, _about_schedule(task.source_ref))
    intent = await db.scalar(
        select(FollowUpIntentRow)
        .where(
            FollowUpIntentRow.status.in_(_INTENT_STATUSES),
            FollowUpIntentRow.updated_at >= since,
            follow_up["status"].as_string() == "failed",
            about,
        )
        .order_by(FollowUpIntentRow.created_at.desc())
        .limit(1)
    )
    if intent is None:
        return None
    return await intent_state(db, intent, user_email=task.created_by)


async def incident_conversation(db: AsyncSession, task: Any) -> str | None:
    """The conversation the agent was given a failed task (or its schedule's current incident) in."""

    follow_up = FollowUpIntentRow.event_payload["follow_up"]
    about = follow_up["task_id"].as_string() == task.task_id
    if task.source_type == "scheduler" and task.source_ref:
        incident = _about_schedule(task.source_ref)
        last_success = await _last_success(db, task.source_ref)
        if last_success is not None:
            # An earlier incident ended with that success; its chat is not this failure's.
            incident = and_(incident, FollowUpIntentRow.created_at > last_success)
        about = or_(about, incident)
    conversation_id: str | None = await db.scalar(
        select(FollowUpIntentRow.conversation_id)
        .where(
            FollowUpIntentRow.status.in_(_INTENT_STATUSES),
            follow_up["status"].as_string() == "failed",
            about,
        )
        .order_by(FollowUpIntentRow.created_at.desc())
        .limit(1)
    )
    return conversation_id
