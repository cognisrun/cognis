"""Every result of board work within the finish window has its on_finish run.

The in-process trigger of ``core/work_finish_hooks.py`` sees only commits made
on its own replica while it runs; a crash, a restart or a dropped pass leaves a
result without its run. This pass repeats the same scan over every owner's
board work at startup and every ``INTERVAL_SECONDS``. Replicas may run it at the
same time: the deterministic action run decides which submission wins.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cognis.core.work_finish_hooks import WorkFinishHooks

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 600.0


class WorkFinishReconciler:
    """Controller-owned periodic pass; the action run identity fences replicas."""

    def __init__(self, hooks: WorkFinishHooks, *, interval_seconds: float = INTERVAL_SECONDS):
        self.hooks = hooks
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        """Run the first pass now, then every interval."""
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="work-finish-reconciler")

    async def stop(self) -> None:
        """Cancel the loop; an interrupted pass is repeated by the next start."""
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def reconcile(self) -> int:
        """One pass over every owner's board work; returns the runs it submitted."""
        submitted = await self.hooks.finish()
        if submitted:
            logger.info("work finish reconciler submitted runs count=%d", submitted)
        return submitted

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Work finish reconciliation failed category=%s", type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
