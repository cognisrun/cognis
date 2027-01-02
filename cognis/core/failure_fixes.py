"""Asking an agent to fix a failure that reached the person.

A failed background task (a schedule's fire, a one-off task) belongs to its agent. The request goes
to the conversation where the agent already handles the incident (its failure follow-up), else to
the agent's main chat, as one user message with the task reference. One request per failed task:
repeats are the same admitted turn.

A system notice (``core/inbox.SystemNotice``) belongs to nobody's work, so its request goes to the
person's main assistant (``core/setup.resolve_main_assistant``) in its main chat, with a reference
built from the notice's own facts and content-free subject. One request per occurrence: the caller
names the occurrence it showed, and the admission transaction admits it only while that occurrence
is still open and visible to the person.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.feedback.primitives import FeedbackError
from cognis.core.follow_up_progress import incident_conversation, keyed_turn_state
from cognis.core.inbox import NoticeSubject, notice_fix_available, notice_visible
from cognis.core.message_envelope import message_metadata
from cognis.core.setup import resolve_main_assistant
from cognis.models.rich_actions import AgentFixState
from cognis.store.direct_turns import DirectTurnConflictError
from cognis.store.models import (
    Agent,
    Conversation,
    DirectTurnRequestRow,
    InboxNotificationRow,
    Schedule,
    Task,
)
from cognis.store.queries import get_agent_direct_conversation

if TYPE_CHECKING:
    from cognis.core.turn_scheduler import TurnScheduler

_STATES: dict[str, AgentFixState] = {
    "pending": "working",
    "running": "working",
    "done": "replied",
    "failed": "failed",
}


@dataclass(frozen=True)
class FailureFixTarget:
    """Who handles a failed task, where, and how far a request got."""

    agent_id: str
    agent_name: str
    conversation_id: str | None
    state: AgentFixState


def _scope(user_email: str) -> str:
    return f"failure-fix:{user_email}"


def _notice_scope(user_email: str) -> str:
    return f"system-fix:{user_email}"


def _notice_key(notification_id: str, occurrence: int) -> str:
    return f"{notification_id}:{occurrence}"


class _NoticeChanged(Exception):
    """The occurrence the person saw is no longer the open one."""


async def failure_fix_target(db: AsyncSession, task: Task) -> FailureFixTarget | None:
    """The agent and conversation a failed ``task`` goes to, with the request's state."""

    if task.status != "failed" or not task.agent_id:
        return None
    agent = await db.get(Agent, task.agent_id)
    name = (agent.display_name or agent.name if agent else None) or task.agent_id
    owner = task.created_by
    # Once a request is admitted, its conversation is the destination, so Discuss opens
    # the chat that got it even when an incident chat appears later.
    conversation_id: str | None = await db.scalar(
        select(DirectTurnRequestRow.conversation_id).where(
            DirectTurnRequestRow.idempotency_scope == _scope(owner),
            DirectTurnRequestRow.idempotency_key == task.task_id,
        )
    )
    if conversation_id is None:
        conversation_id = await incident_conversation(db, task)
    if conversation_id is not None:
        conversation = await db.get(Conversation, conversation_id)
        if (
            conversation is None
            or conversation.user_email != owner
            or conversation.status != "active"
        ):
            conversation_id = None
    if conversation_id is None:
        main = await get_agent_direct_conversation(db, owner, task.agent_id)
        conversation_id = main.conversation_id if main is not None else None
    progress = await keyed_turn_state(db, scope=_scope(owner), key=task.task_id)
    return FailureFixTarget(
        agent_id=task.agent_id,
        agent_name=name,
        conversation_id=conversation_id,
        state="none" if progress is None else _STATES[progress],
    )


async def request_failure_fix(
    factory: async_sessionmaker[AsyncSession],
    scheduler: TurnScheduler,
    *,
    user_email: str,
    task_id: str,
    body: str,
    main_chat: Callable[[str, str], Awaitable[str]],
) -> FailureFixTarget:
    """Send the person's request with the task reference to the agent; repeats reuse the turn.

    ``main_chat(user_email, agent_id)`` returns the agent's main chat, creating it when the
    person has none yet.
    """

    async with factory() as db:
        task = await db.get(Task, task_id)
        if task is None or task.created_by != user_email:
            raise FeedbackError(404, "not_found", "Task not found")
        target = await failure_fix_target(db, task)
        reference = f"The background task “{task.title}” ({task.task_id}) failed"
        if task.source_type == "scheduler" and task.source_ref:
            schedule = await db.get(Schedule, task.source_ref)
            if schedule is not None:
                reference += (
                    f"; it is a run of the schedule “{schedule.name}” ({schedule.schedule_id})"
                )
                if not schedule.enabled:
                    reference += ", which switched itself off after repeated failures"
        reference += "."
    if target is None:
        raise FeedbackError(409, "not_a_failure", "Only a failed task can go to its agent")
    conversation_id = target.conversation_id or await main_chat(user_email, target.agent_id)
    if target.state == "none":
        error = await scheduler.submit_turn(
            conversation_id,
            f"{body}\n\n{reference}",
            user_email=user_email,
            user_message_metadata=message_metadata(channel="web"),
            idempotency_scope=_scope(user_email),
            idempotency_key=task_id,
        )
        if error is not None:
            raise FeedbackError(409, error.code, error.message)
    async with factory() as db:
        task = await db.get(Task, task_id)
        assert task is not None
        current = await failure_fix_target(db, task)
    assert current is not None
    return current


async def notice_fix_target(
    db: AsyncSession, notice: InboxNotificationRow, occurrence: int
) -> FailureFixTarget | None:
    """Who got, or would get, the request about a notice's ``occurrence``, and its state.

    An admitted request is reported as admitted: its agent and conversation, whichever
    assistant is the person's main one now. Only an occurrence nobody asked about yet
    goes to the current main assistant.
    """

    owner = notice.user_email
    admitted = await _admitted_notice_fix(db, notice, occurrence)
    if admitted is not None:
        return admitted
    agent = await resolve_main_assistant(db, owner)
    if agent is None:
        return None
    main = await get_agent_direct_conversation(db, owner, agent.agent_id)
    return FailureFixTarget(
        agent_id=agent.agent_id,
        agent_name=agent.display_name or agent.name,
        conversation_id=main.conversation_id if main is not None else None,
        state="none",
    )


async def _admitted_notice_fix(
    db: AsyncSession, notice: InboxNotificationRow, occurrence: int
) -> FailureFixTarget | None:
    """The request admitted for ``occurrence`` of ``notice``, or None when none was.

    The notice's own marker names the last admitted occurrence and its turn; an older
    occurrence is found by its admission row. It links the chat the request went to
    while the person can still open it (also archived), else no chat: another chat
    never stands in for it. A purged chat takes its admission row along; the marker
    then still answers, the request being over.
    """
    owner = notice.user_email
    scope = _notice_scope(owner)
    marked = notice.fix_admitted_occurrence == occurrence and notice.fix_turn_id is not None
    request = await db.scalar(
        select(DirectTurnRequestRow).where(
            DirectTurnRequestRow.turn_id == notice.fix_turn_id
            if marked
            else DirectTurnRequestRow.idempotency_key
            == _notice_key(notice.notification_id, occurrence),
            DirectTurnRequestRow.idempotency_scope == scope,
        )
    )
    if request is None:
        if not marked or notice.fix_agent_id is None:
            return None
        agent_id, conversation_id, state = notice.fix_agent_id, None, _STATES["done"]
    else:
        conversation = await db.get(Conversation, request.conversation_id)
        accessible = (
            conversation is not None
            and conversation.user_email == owner
            and conversation.status != "deleted"
        )
        progress = await keyed_turn_state(db, scope=scope, key=request.idempotency_key)
        assert progress is not None
        agent_id = request.agent_id
        conversation_id = request.conversation_id if accessible else None
        state = _STATES[progress]
    agent = await db.get(Agent, agent_id)
    return FailureFixTarget(
        agent_id=agent_id,
        agent_name=(agent.display_name or agent.name) if agent is not None else agent_id,
        conversation_id=conversation_id,
        state=state,
    )


def _notice_reference(notice: InboxNotificationRow) -> str:
    subject = NoticeSubject.model_validate(notice.subject or {}).model_dump(exclude_none=True)
    reference = f"Cognis notice “{notice.title}” ({notice.kind}, {notice.notification_id})"
    if notice.body:
        reference += f": {notice.body}"
    if subject:
        reference += "\nAbout: " + ", ".join(f"{name} {value}" for name, value in subject.items())
    return reference


async def request_notice_fix(
    factory: async_sessionmaker[AsyncSession],
    scheduler: TurnScheduler,
    *,
    user_email: str,
    notification_id: str,
    occurrence: int,
    body: str,
    main_chat: Callable[[str, str], Awaitable[str]],
) -> FailureFixTarget:
    """Send the person's request about ``occurrence`` of a notice to their main assistant.

    Repeats for one occurrence, also concurrent ones, return the one admitted turn; a
    request for an occurrence that is no longer open is refused (409 ``notice_changed``)
    unless it was admitted before. A request that is refused before it is admitted (the
    notice changed, the queue is full, a duplicate won the key) reports the admitted
    turn when there is one and its own refusal only when there is none.
    """

    key = _notice_key(notification_id, occurrence)

    async def admitted_or_raise(refusal: BaseException) -> FailureFixTarget:
        async with factory() as db:
            notice = await db.get(InboxNotificationRow, notification_id)
            if (
                notice is not None
                and notice.user_email == user_email
                and await notice_visible(db, notice)
            ):
                admitted = await _admitted_notice_fix(db, notice, occurrence)
                if admitted is not None:
                    return admitted
        raise refusal

    try:
        async with factory() as db:
            target = await _visible_notice_target(db, user_email, notification_id, occurrence)
            if target.state != "none":
                return target
            notice = await db.get(InboxNotificationRow, notification_id)
            assert notice is not None
            if not notice_fix_available(notice):
                raise FeedbackError(409, "not_fixable", "This notification has nothing to fix")
            if notice.occurrence != occurrence:
                raise FeedbackError(409, "notice_changed", "This notification changed; reload it")
            reference = _notice_reference(notice)
    except FeedbackError as refusal:
        if refusal.status == 404:
            raise
        return await admitted_or_raise(refusal)
    conversation_id = target.conversation_id or await main_chat(user_email, target.agent_id)

    async def admit(session: AsyncSession, row: DirectTurnRequestRow, created: bool) -> None:
        # The durable decision: only the open occurrence the person saw is admitted, once;
        # the notice records it in this transaction.
        if not created:
            return
        current = await session.get(
            InboxNotificationRow, notification_id, with_for_update=True, populate_existing=True
        )
        if (
            current is None
            or current.occurrence != occurrence
            or current.fix_admitted_occurrence == occurrence
            or not notice_fix_available(current)
            or not await notice_visible(session, current)
        ):
            raise _NoticeChanged
        current.fix_admitted_occurrence = occurrence
        current.fix_turn_id = row.turn_id
        current.fix_agent_id = row.agent_id

    try:
        error = await scheduler.submit_turn(
            conversation_id,
            f"{body}\n\n{reference}",
            user_email=user_email,
            user_message_metadata=message_metadata(channel="web"),
            idempotency_scope=_notice_scope(user_email),
            idempotency_key=key,
            admission_transaction_participant=admit,
        )
    except _NoticeChanged:
        return await admitted_or_raise(
            FeedbackError(409, "notice_changed", "This notification changed; reload it")
        )
    except DirectTurnConflictError as conflict:
        # A concurrent request with another text won the key.
        return await admitted_or_raise(conflict)
    if error is not None:
        return await admitted_or_raise(FeedbackError(409, error.code, error.message))
    async with factory() as db:
        return await _visible_notice_target(db, user_email, notification_id, occurrence)


async def _visible_notice_target(
    db: AsyncSession, user_email: str, notification_id: str, occurrence: int
) -> FailureFixTarget:
    notice = await db.get(InboxNotificationRow, notification_id)
    if notice is None or notice.user_email != user_email or not await notice_visible(db, notice):
        raise FeedbackError(404, "not_found", "Notification not found")
    target = await notice_fix_target(db, notice, occurrence)
    if target is None:
        raise FeedbackError(409, "no_main_assistant", "You have no assistant to ask yet")
    return target


async def notice_fix_status(
    db: AsyncSession, *, user_email: str, notification_id: str, occurrence: int
) -> FailureFixTarget | None:
    """Fix it for one shown occurrence, or ``None`` when there is nothing to offer."""
    try:
        target = await _visible_notice_target(db, user_email, notification_id, occurrence)
    except FeedbackError:
        return None
    if target.state != "none":
        return target
    notice = await db.get(InboxNotificationRow, notification_id)
    assert notice is not None
    if notice.occurrence != occurrence or not notice_fix_available(notice):
        return None
    return target
