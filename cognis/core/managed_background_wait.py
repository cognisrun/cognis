"""Find managed workers whose background wait can no longer end normally.

A worker turn that ends while background commands it started still run leaves
its agent link in the ``background`` turn state: the commands' results resume
the worker, and the controller is notified when the worker finally settles. A
command can end without its result reaching the worker (an executor restart,
a lost callback); the reconciler then tells the controller the work needs
attention.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any

from cognis.core.conversation_ongoing_work import (
    BackgroundShellSnapshot,
    read_background_shells,
    running_background_shells,
)
from cognis.logging import get_logger
from cognis.store.models import ManagedConversationLink
from cognis.store.queries import list_managed_background_waits

logger = get_logger(__name__)

# A wait is checked only after it has lasted this long, so a command that just
# finished has time to deliver its result.
MANAGED_BACKGROUND_WAIT_GRACE_SECONDS = 120
# How long the worker's executors may stay unreadable or disconnected before
# the wait is given up; a reconnecting executor still delivers its results.
MANAGED_BACKGROUND_WAIT_UNCONFIRMED_SECONDS = 3600
_PAGE_SIZE = 200

LOST_BACKGROUND_COMMANDS = (
    "The worker's background commands ended without their results reaching the worker."
)
UNCONFIRMED_BACKGROUND_COMMANDS = (
    "The worker's background commands could not be confirmed as running for an hour."
)


def lost_background_wait_reason(
    link: ManagedConversationLink,
    snapshot: BackgroundShellSnapshot | None,
    *,
    now: datetime,
) -> str | None:
    """Return why a background wait is over, or ``None`` while it may still end normally.

    ``snapshot`` lists the background commands of all connected executors,
    ``None`` when they could not be read.
    """
    if snapshot is not None and running_background_shells(
        snapshot.for_conversation(
            user_email=link.user_email, conversation_id=link.target_conversation_id
        )
    ):
        return None
    metadata = link.control_metadata if isinstance(link.control_metadata, dict) else {}
    recorded = metadata.get("background_shells")
    recorded_executors = {
        str(shell.get("executor_id"))
        for shell in (recorded if isinstance(recorded, list) else [])
        if isinstance(shell, dict) and shell.get("executor_id")
    }
    if snapshot is not None and recorded_executors <= snapshot.executor_ids:
        return LOST_BACKGROUND_COMMANDS
    updated_at = link.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    if (now - updated_at).total_seconds() < MANAGED_BACKGROUND_WAIT_UNCONFIRMED_SECONDS:
        return None
    return UNCONFIRMED_BACKGROUND_COMMANDS


class ManagedBackgroundWaitReconciler:
    """Periodically end background waits whose commands can no longer resume the worker."""

    def __init__(
        self,
        *,
        session_factory: Any,
        turn_scheduler: Any,
        providers: Any,
        interval_seconds: int = 60,
    ) -> None:
        self._session_factory = session_factory
        self._turn_scheduler = turn_scheduler
        self._providers = providers
        self._interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        """Start the periodic pass."""
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop(), name="managed-background-waits")

    async def stop(self) -> None:
        """Stop the periodic pass."""
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run_once(self) -> int:
        """Check every background wait older than the grace period once.

        Executors are read once per pass. Returns how many waits ended.
        """
        now = datetime.now(UTC)
        updated_before = now - timedelta(seconds=MANAGED_BACKGROUND_WAIT_GRACE_SECONDS)
        snapshot: BackgroundShellSnapshot | None = None
        snapshot_read = False
        after: tuple[datetime, str] | None = None
        ended = 0
        while True:
            async with self._session_factory() as session:
                links = await list_managed_background_waits(
                    session, updated_before=updated_before, after=after, limit=_PAGE_SIZE
                )
            if not links:
                return ended
            if not snapshot_read:
                snapshot = await read_background_shells(self._providers)
                snapshot_read = True
            for link in links:
                reason = lost_background_wait_reason(link, snapshot, now=now)
                if (
                    reason is not None
                    and await self._turn_scheduler.end_lost_managed_background_wait(
                        link, reason=reason
                    )
                ):
                    ended += 1
            if len(links) < _PAGE_SIZE:
                return ended
            after = (links[-1].updated_at, links[-1].link_id)

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.warning("managed background wait reconciliation failed", exc_info=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_seconds)
