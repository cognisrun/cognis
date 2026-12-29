"""Asking an agent to fix a background failure that reached the person.

A failed background task (a schedule's fire, a one-off task) belongs to its agent. The request goes
to the conversation where the agent already handles the incident (its failure follow-up), else to
the agent's main chat, as one user message with the task reference. One request per failed task:
repeats are the same admitted turn.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.feedback.primitives import FeedbackError
from cognis.core.follow_up_progress import incident_conversation, keyed_turn_state
from cognis.core.message_envelope import message_metadata
from cognis.models.rich_actions import AgentFixState
from cognis.store.models import Agent, Conversation, DirectTurnRequestRow, Schedule, Task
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
