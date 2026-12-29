"""Queued board work is admitted when its agent's slot has room.

Runs at startup and every ``INTERVAL_SECONDS`` under the shared maintenance lease.
The run-end hook in ``TaskQueue`` admits the next work right away; this pass covers
a replica that died before it, a failed hook and limits raised later. Correctness
does not depend on the lease: ``work_slots.admit`` locks the slot.
"""

from __future__ import annotations

from typing import Any

from cognis.core.work_slots import admit_slot, waiting_slots
from cognis.logging import get_logger

logger = get_logger(__name__)

INTERVAL_SECONDS = 30.0
RESOURCE_KEY = "work-slot-admission"


class WorkSlotAdmission:
    """Admits queued board work; owned by the controller's periodic maintenance loop."""

    def __init__(self, session_factory: Any, task_queue: Any) -> None:
        self._session_factory = session_factory
        self._task_queue = task_queue

    async def reconcile(self) -> int:
        """One pass; returns how many tasks this pass readied."""
        admitted = 0
        for slot in await waiting_slots(self._session_factory):
            admitted += len(await admit_slot(self._session_factory, slot))
        if admitted:
            await self._task_queue.wake()
        return admitted
