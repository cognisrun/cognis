"""Workflow waits past their deadline end with their step's ``on_timeout``.

Runs at startup and every ``INTERVAL_SECONDS`` under the shared maintenance lease
(``run_periodic_maintenance``), so one replica scans at a time. Correctness does
not depend on the lease: each expiry is settled through ``resolve_wait``, whose
compare-and-set makes a timeout racing a resume, or another replica, end the wait
once. The engine applies ``on_timeout`` when the readied task runs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from cognis.core.workflow_waits import WaitResumeError, expired_waits
from cognis.logging import get_logger

logger = get_logger(__name__)

INTERVAL_SECONDS = 60.0
RESOURCE_KEY = "workflow-wait-timeouts"


class WorkflowWaitTimeouts:
    """Ends expired waits; owned by the controller's periodic maintenance loop."""

    def __init__(self, session_factory: Any, task_queue: Any) -> None:
        self._session_factory = session_factory
        self._task_queue = task_queue

    async def reconcile(self) -> int:
        """One pass; returns how many waits this pass ended."""
        ended = 0
        for wait in await expired_waits(self._session_factory, now=datetime.now(UTC)):
            try:
                result = await self._task_queue.resume_wait(
                    wait.task_id,
                    key=wait.key,
                    generation=wait.generation,
                    outcome="timeout",
                    resolved_by="timeout",
                )
            except WaitResumeError as exc:
                # A resume or another replica settled it first.
                logger.info(
                    "workflow: wait timeout not applied",
                    extra={"extra_data": {"task_id": wait.task_id, "code": exc.code}},
                )
                continue
            ended += int(result.resumed)
        if ended:
            logger.info("workflow: waits timed out", extra={"extra_data": {"count": ended}})
        return ended
