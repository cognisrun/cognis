"""Whose an ``a2a_tasks`` row is: of a person on another instance, or of a program with a key.

A row names exactly one of the two. Everybody else handles one ID, the ``principal_id`` of the
access, and asks here what that means for the row.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, update
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.a2a_policy import is_access_key
from cognis.core.federation.events import EventKind, ResourceType
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.workers import wake_after_commit
from cognis.store.federation_models import (
    A2ATaskRow,
    AgentAccessKeyRow,
    FederatedPrincipalRow,
)


def owned_by(principal_id: str) -> dict[str, str]:
    """Return the columns that make a new row this caller's."""
    column = "access_key_id" if is_access_key(principal_id) else "principal_id"
    return {column: principal_id}


def is_of(principal_id: str) -> ColumnElement[bool]:
    """Match the rows of this caller."""
    if is_access_key(principal_id):
        return A2ATaskRow.access_key_id == principal_id
    return A2ATaskRow.principal_id == principal_id


def principal_of(task: A2ATaskRow) -> str:
    """Return the ID of the caller whose task this is."""
    principal_id = task.principal_id or task.access_key_id
    assert principal_id is not None
    return principal_id


async def lock_caller(session: AsyncSession, principal_id: str) -> None:
    """Let the requests of one caller wait for each other until the transaction ends."""
    # An update locks the row on SQLite as well.
    if is_access_key(principal_id):
        await session.execute(
            update(AgentAccessKeyRow)
            .where(AgentAccessKeyRow.access_key_id == principal_id)
            .values(name=AgentAccessKeyRow.name)
            .execution_options(synchronize_session=False)
        )
        return
    await session.execute(
        update(FederatedPrincipalRow)
        .where(FederatedPrincipalRow.principal_id == principal_id)
        .values(last_used_at=FederatedPrincipalRow.last_used_at)
        .execution_options(synchronize_session=False)
    )


async def tell_caller(session: AsyncSession, task: A2ATaskRow) -> None:
    """Announce a new version of a task, in the transaction that made it. Never commits."""
    if task.access_key_id is not None:
        # Whoever follows the task looks at it.
        await wake_after_commit(session)
        return
    person = await session.get_one(FederatedPrincipalRow, task.principal_id)
    await enqueue_events(
        session,
        [
            OutboundEvent(
                instance_id=person.instance_id,
                kind=EventKind.RESOURCE_UPDATED,
                resource_type=ResourceType.A2A_TASK,
                resource_id=task.task_id,
                recipient=person.username,
                version=task.version,
            )
        ],
    )
