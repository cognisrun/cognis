"""Daily session renewal of long-lived chats.

Main, agent-direct and channel chats run for days. Once such a chat has been
quiet for ``session.long_lived_chat_idle_compaction_seconds`` and its session is
older than :data:`RENEWAL_MIN_SESSION_AGE`, the session is compacted with the
long-lived summary and rotated. :class:`ChatRenewalSweep` does that while the
chat is quiet, normally at night; the first turn of a chat the sweep missed does
it before the turn starts (the idle checkpoint in the turn scheduler).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.compaction.publication import CompactionOwnershipLost
from cognis.core.direct_turn_runtime import DIRECT_TURN_LEASE_SECONDS
from cognis.core.long_lived_chat import is_long_lived_chat_context
from cognis.core.orchestration_policy import is_managed_agent_conversation_context
from cognis.logging import get_logger
from cognis.models.session import ConversationContext
from cognis.store.coordination import DatabaseLeaseStore, Lease
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.project_queries import list_quiet_long_lived_conversations

logger = get_logger(__name__)

# Below a day, so a renewal at any hour still leaves the next night's quiet
# period eligible and renewals settle there instead of drifting into the day.
RENEWAL_MIN_SESSION_AGE = timedelta(hours=20)
RENEWAL_SWEEP_INTERVAL_SECONDS = 600.0
# Owner prefix of a conversation lease held by a renewal rather than a turn.
RENEWAL_LEASE_OWNER_PREFIX = "chat-renewal:"
_SWEEP_RENEWALS_PER_PASS = 20
_SWEEP_PAGE_SIZE = 200
# A chat that was busy or hit an error is retried after new activity or after
# this long, so it never takes the pass budget from the chats behind it.
_BUSY_RETRY_AFTER = timedelta(hours=1)
_NOT_RENEWED_RETRY_AFTER = timedelta(hours=6)

ChatRenewalOutcome = Literal["renewed", "not_renewed", "not_due", "busy"]


def is_renewing_chat_context(context: ConversationContext | None) -> bool:
    """Return whether *context* is a long-lived chat whose session renews daily.

    Managed agent conversations also count as long-lived, but each carries one
    delegated task; a renewal would demote that task to history.
    """

    return is_long_lived_chat_context(context) and not is_managed_agent_conversation_context(
        context
    )


async def chat_renewal_holds(session: AsyncSession, conversation_id: str) -> bool:
    """Return whether a renewal between turns holds the conversation now.

    A renewal holds the lease from before it moves the active session until the
    renewed session is complete, so a reader that locked the conversation row
    and sees no renewal reads a complete active session.
    """

    owner = await DatabaseLeaseStore.current_owner_in_session(
        session, conversation_lease_key(conversation_id)
    )
    return owner is not None and owner.startswith(RENEWAL_LEASE_OWNER_PREFIX)


def session_renewal_due(started_at: datetime | None, *, now: datetime) -> bool:
    """Return whether a session that started at *started_at* is old enough to renew."""

    if started_at is None:
        return False
    started = started_at.replace(tzinfo=UTC) if started_at.tzinfo is None else started_at
    return now - started >= RENEWAL_MIN_SESSION_AGE


@dataclass
class ConversationLeaseFence:
    """A conversation's direct-turn lease held by a renewal between turns.

    While held, no controller claims a turn of the conversation. The compaction
    path asserts it before publishing, and the rotation transaction re-checks
    the lease, so a lost lease aborts the renewal instead of rotating under a
    running turn.
    """

    lease_store: DatabaseLeaseStore
    lease: Lease

    async def assert_current(self, session: AsyncSession | None = None) -> None:
        """Raise unless the lease is still held."""

        current = (
            await self.lease_store.is_current_in_session(session, self.lease)
            if session is not None
            else await self.lease_store.is_current(self.lease)
        )
        if not current:
            raise CompactionOwnershipLost(f"conversation lease lost: {self.lease.resource_key}")

    async def keep_alive(self) -> None:
        """Renew the lease until cancelled or lost."""

        while True:
            await asyncio.sleep(DIRECT_TURN_LEASE_SECONDS / 3)
            try:
                renewed = await self.lease_store.renew(
                    self.lease, ttl_seconds=DIRECT_TURN_LEASE_SECONDS
                )
            except Exception:
                logger.warning(
                    "chat renewal: lease renewal failed",
                    extra={"extra_data": {"resource_key": self.lease.resource_key}},
                    exc_info=True,
                )
                continue
            if renewed is None:
                logger.warning(
                    "chat renewal: lease lost",
                    extra={"extra_data": {"resource_key": self.lease.resource_key}},
                )
                return


class RenewalScheduler(Protocol):
    """Turn-scheduler operations the sweep needs."""

    async def long_lived_chat_renewal_settings(self) -> tuple[int, int]: ...

    async def renew_quiet_chat_session(self, conversation_id: str) -> ChatRenewalOutcome: ...


class ChatRenewalSweep:
    """Renew quiet long-lived chats; one controller runs it at a time."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        scheduler: RenewalScheduler,
    ) -> None:
        self._session_factory = session_factory
        self._scheduler = scheduler
        # Chats that were not renewed: their activity at the time and when to
        # retry them without new activity.
        self._deferred: dict[str, tuple[datetime, datetime]] = {}

    async def sweep(self) -> None:
        """Renew the due chats of one pass."""

        quiet_seconds, _ = await self._scheduler.long_lived_chat_renewal_settings()
        if quiet_seconds <= 0:
            return
        now = datetime.now(UTC)
        seen: set[str] = set()
        after: tuple[datetime, str] | None = None
        attempted = 0
        while True:
            async with self._session_factory() as db_session:
                page = await list_quiet_long_lived_conversations(
                    db_session,
                    quiet_since=now - timedelta(seconds=quiet_seconds),
                    session_started_before=now - RENEWAL_MIN_SESSION_AGE,
                    limit=_SWEEP_PAGE_SIZE,
                    after=after,
                )
            for conversation_id, last_message_at in page:
                deferred = self._deferred.get(conversation_id)
                if deferred is not None and deferred[0] == last_message_at and now < deferred[1]:
                    seen.add(conversation_id)
                    continue
                if attempted >= _SWEEP_RENEWALS_PER_PASS:
                    # The scan is incomplete: keep every deferral for the next pass.
                    return
                seen.add(conversation_id)
                attempted += 1
                await self._renew(conversation_id, last_message_at, now=now)
            if len(page) < _SWEEP_PAGE_SIZE:
                # Every candidate was seen: forget chats that no longer qualify.
                self._deferred = {
                    conversation_id: deferred
                    for conversation_id, deferred in self._deferred.items()
                    if conversation_id in seen
                }
                return
            after = (page[-1][1], page[-1][0])

    async def _renew(
        self, conversation_id: str, last_message_at: datetime, *, now: datetime
    ) -> None:
        outcome: str
        try:
            outcome = await self._scheduler.renew_quiet_chat_session(conversation_id)
        except Exception:
            logger.warning(
                "chat renewal: renewal failed",
                extra={"extra_data": {"conversation_id": conversation_id}},
                exc_info=True,
            )
            outcome = "error"
        logger.info(
            "chat renewal: pass result",
            extra={"extra_data": {"conversation_id": conversation_id, "outcome": outcome}},
        )
        if outcome == "renewed":
            self._deferred.pop(conversation_id, None)
        elif outcome in {"busy", "error"}:
            self._deferred[conversation_id] = (last_message_at, now + _BUSY_RETRY_AFTER)
        else:
            # A renewal that ran and did not rotate (too few events, a failed
            # summary) may have left a notice in the chat; an hourly repeat
            # only adds notices. It may also have hit a passing failure, so it
            # is retried, rarely. The chat's next turn renews it if still due.
            self._deferred[conversation_id] = (last_message_at, now + _NOT_RENEWED_RETRY_AFTER)
