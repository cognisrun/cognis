"""The turns that work on a task of a remote person, and what they made."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.direct_turns import DirectTurnStatus
from cognis.store.federation_models import A2ATaskRow
from cognis.store.models import ArtifactRecordRow, DeliverableRow, DirectTurnRequestRow

# The states of a task whose work has not ended.
OPEN_STATES: Final = ("submitted", "working")


async def open_task(session: AsyncSession, conversation_id: str) -> A2ATaskRow | None:
    """Return the task that an A2A conversation works on. There is at most one."""
    task: A2ATaskRow | None = await session.scalar(
        select(A2ATaskRow).where(
            A2ATaskRow.conversation_id == conversation_id, A2ATaskRow.state.in_(OPEN_STATES)
        )
    )
    return task


async def task_turns(session: AsyncSession, task: A2ATaskRow) -> list[DirectTurnRequestRow]:
    """Return a task's turns: the admitted one and whatever automatically continued it."""
    turns: list[DirectTurnRequestRow] = []
    following = DirectTurnRequestRow.request_id == task.direct_turn_request_id
    while True:
        request = await session.scalar(
            select(DirectTurnRequestRow).where(following).execution_options(populate_existing=True)
        )
        if request is None or request in turns:
            return turns
        turns.append(request)
        outcome = request.outcome or {}
        if request.status == DirectTurnStatus.ABSORBED and request.absorbed_by_turn_id:
            following = DirectTurnRequestRow.turn_id == request.absorbed_by_turn_id
        elif (
            request.status == DirectTurnStatus.COMPLETED
            and outcome.get("phase") == "automatic_continuation_handoff"
        ):
            following = DirectTurnRequestRow.request_id == outcome["successor_request_id"]
        else:
            return turns


def made_for_task(
    content: ArtifactRecordRow | DeliverableRow,
    task: A2ATaskRow,
    turns: Sequence[DirectTurnRequestRow],
) -> bool:
    """Whether a file or document is a product of this task, and so may be its result.

    What the agent may read elsewhere is its owner's, and what it made for an earlier message
    is the result of that one. A document names the turn that wrote it. A file does not, but
    only the agent and people write in a conversation, so it has to be the agent's and newer
    than every file from before the task. When the clocks of two replicas differ, that can
    withhold a file, and never gives one away.
    """
    if content.conversation_id != task.conversation_id:
        return False
    if isinstance(content, DeliverableRow):
        return content.turn_id in {turn.turn_id for turn in turns}
    if content.message_role == "user" or content.namespace == "videos":
        # The owner's own revision of a file from here, or the output of a background job,
        # which no turn made and which can finish during any later task.
        return False
    return task.files_after is None or as_utc(content.created_at) > as_utc(task.files_after)


def as_utc(value: datetime) -> datetime:
    """SQLite returns timestamps without their zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
