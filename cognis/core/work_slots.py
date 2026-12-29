"""Per-agent slots for board work (docs/specs/work-board-v2.md §9).

A board start declares ``work.agents[].max_parallel``. Its task records a slot key
(owner, document lineage, agent) and the limit, and is submitted as ``queued``.
``admit`` is the only writer that moves a slotted task from ``queued`` to
``ready``: one transaction takes the slot's PostgreSQL advisory lock, counts the
slot's ``ready`` and ``running`` tasks and readies the oldest queued ones whose
dependencies are met, up to the limit, with a ``status = 'queued'`` compare-and-set.
Every replica may call it at any time (on submit, when a dependency or a slotted run
ends, from the reconciler); the lock makes the count and the promotion one step, so
a slot is never over-admitted.

A paused task does not hold a slot, so waits and gates never starve an agent. A
resumed one (a resolved wait or gate, an operator resume) may come back while the
slot is full; it then waits in line: the execution claim (``core/task_execution.py``)
starts a slotted task only under the same lock and while fewer than the limit of the
slot's other tasks run. SQLite ignores advisory locks and serializes writers
instead; the exact guarantee is PostgreSQL's.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final

from sqlalchemy import ColumnElement, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from cognis.logging import get_logger
from cognis.store.models import Task
from cognis.store.queries import get_unmet_dependencies

logger = get_logger(__name__)

#: Statuses that occupy a slot.
OCCUPYING: Final = ("ready", "running")
#: Upper bound of slots one reconciler pass promotes.
RECONCILE_PAGE: Final = 200


def work_slot_key(owner: str, lineage_id: str, agent_id: str) -> str:
    """The slot an owner's board work for one agent on one document waits for."""
    digest = hashlib.sha256(json.dumps(["work_slot", owner, lineage_id, agent_id]).encode())
    return "ws_" + digest.hexdigest()[:40]


async def admit(db: AsyncSession, slot: str) -> list[str]:
    """Ready the slot's oldest queued tasks while it has room; the caller commits.

    Returns the task IDs this call moved to ``ready``.
    """

    await _lock(db, slot)
    occupied = int(
        await db.scalar(
            select(func.count())
            .select_from(Task)
            .where(Task.work_slot == slot, Task.status.in_(OCCUPYING))
        )
        or 0
    )
    queued = (
        await db.execute(
            select(Task.task_id, Task.work_slot_limit)
            .where(Task.work_slot == slot, Task.status == "queued")
            .order_by(Task.created_at.asc(), Task.task_id.asc())
        )
    ).all()
    admitted: list[str] = []
    for task_id, limit in queued:
        # Each task carries the limit its start declared; a lowered limit applies
        # to later starts, never to work that is already running.
        if occupied >= max(1, int(limit or 1)):
            break
        if await get_unmet_dependencies(db, task_id):
            continue
        moved = await db.execute(
            update(Task)
            .where(Task.task_id == task_id, Task.status == "queued")
            .values(status="ready")
        )
        if int(getattr(moved, "rowcount", 0) or 0) == 1:
            admitted.append(task_id)
            occupied += 1
    return admitted


async def _lock(db: AsyncSession, slot: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"work_slot:{slot}"}
        )


def _running_elsewhere(task: Any) -> Any:
    other = aliased(Task)
    return (
        select(func.count())
        .select_from(other)
        .where(
            other.work_slot == task.work_slot,
            other.status == "running",
            other.task_id != task.task_id,
        )
        .scalar_subquery()
    )


def runnable() -> ColumnElement[bool]:
    """Claim filter: unslotted, or fewer than the limit of the slot's other tasks run."""
    return or_(
        Task.work_slot.is_(None),
        _running_elsewhere(Task) < func.coalesce(Task.work_slot_limit, 1),
    )


async def may_start(db: AsyncSession, task_id: str) -> bool:
    """Whether a task may start running now; locks its slot until the caller commits.

    The execution claim calls it in its own transaction, so two replicas never start
    more than the limit of one slot's tasks.
    """

    row = (
        await db.execute(
            select(Task.work_slot, Task.work_slot_limit).where(Task.task_id == task_id)
        )
    ).one_or_none()
    if row is None or row.work_slot is None:
        return True
    await _lock(db, str(row.work_slot))
    running = int(
        await db.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.work_slot == row.work_slot,
                Task.status == "running",
                Task.task_id != task_id,
            )
        )
        or 0
    )
    return running < max(1, int(row.work_slot_limit or 1))


async def admit_slot(session_factory: Any, slot: str) -> list[str]:
    """``admit`` in its own transaction."""

    async with session_factory() as db:
        admitted = await admit(db, slot)
        await db.commit()
    if admitted:
        logger.info(
            "work slots: queued work admitted",
            extra={"extra_data": {"slot": slot, "count": len(admitted)}},
        )
    return admitted


async def slot_of(session_factory: Any, task_id: str) -> str | None:
    """The slot a task waits for or holds, if it is slotted board work."""

    async with session_factory() as db:
        slot = await db.scalar(select(Task.work_slot).where(Task.task_id == task_id))
        return str(slot) if slot is not None else None


async def waiting_slots(session_factory: Any, *, limit: int = RECONCILE_PAGE) -> list[str]:
    """Slots with queued work and room for it, in a stable order.

    Full slots are left out, so they never crowd out one that can admit work.
    """

    other = aliased(Task)
    occupied = (
        select(func.count())
        .select_from(other)
        .where(other.work_slot == Task.work_slot, other.status.in_(OCCUPYING))
        .scalar_subquery()
    )
    async with session_factory() as db:
        rows = await db.scalars(
            select(Task.work_slot)
            .where(
                Task.work_slot.is_not(None),
                Task.status == "queued",
                occupied < func.coalesce(Task.work_slot_limit, 1),
            )
            .group_by(Task.work_slot)
            .order_by(Task.work_slot.asc())
            .limit(limit)
        )
        return [str(slot) for slot in rows]
