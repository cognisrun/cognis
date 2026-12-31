"""What a parked direct turn waits for, read from its durable row.

``TurnScheduler`` parks a turn whose model or another required service asks for a
later retry: the row is ``recoverable``, ``next_attempt_at`` says when it resumes and
``outcome`` says why. Everything that tells an agent or a person about the wait
derives it here on read, so it is the same on every replica and ends with the wait.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.followups import (
    FollowUpMetadata,
    FollowUpMode,
    FollowUpOriginKind,
    FollowUpRelevanceHint,
    FollowUpRequiredAction,
    FollowUpStatus,
    OtherFollowUp,
    build_follow_up_id,
    truncate_follow_up_text,
)
from cognis.providers.llm.errors import MidStreamErrorCategory
from cognis.store.direct_turns import DirectTurnStatus
from cognis.store.models import DirectTurnRequestRow, ManagedConversationLink

# A longer wait ends a joined wait early and is reported to the controller.
LONG_PARK_SECONDS = 300
# Marks the notice that managed work waits for its model or another service.
PARKED_TURN_ID_KEY = "parked_turn_id"
# The attempt of the turn that was parked; a later park is a different wait.
PARKED_ATTEMPT_KEY = "parked_attempt"

ParkedReason = Literal["rate_limit", "quota", "provider_outage", "executor_unavailable", "other"]

_REASON_BY_CATEGORY: dict[str, ParkedReason] = {
    MidStreamErrorCategory.RATE_LIMIT.value: "rate_limit",
    MidStreamErrorCategory.QUOTA_EXHAUSTED.value: "quota",
    MidStreamErrorCategory.PROVIDER_5XX.value: "provider_outage",
    MidStreamErrorCategory.CONNECTION.value: "provider_outage",
    MidStreamErrorCategory.IDLE_TIMEOUT_RAW.value: "provider_outage",
    MidStreamErrorCategory.IDLE_TIMEOUT_ACTIVITY.value: "provider_outage",
    MidStreamErrorCategory.IDLE_TIMEOUT_REASONING.value: "provider_outage",
}
_REASON_BY_INTERRUPTION: dict[str, ParkedReason] = {
    "provider_error:llm": "provider_outage",
    "executor_unavailable": "executor_unavailable",
}
_REASON_TEXT: dict[ParkedReason, str] = {
    "rate_limit": "its model's rate limit is reached",
    "quota": "its model provider's quota is used up",
    "provider_outage": "its model provider is unavailable",
    "executor_unavailable": "its executor is unavailable",
    "other": "a service it needs is temporarily unavailable",
}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True, slots=True)
class ParkedTurn:
    """One direct turn that resumes by itself at ``until``."""

    conversation_id: str
    turn_id: str
    attempt: int
    reason: ParkedReason
    until: datetime
    provider_id: str | None = None
    model: str | None = None
    # Decided once, when the turn was parked: the scheduler and a joined wait must agree
    # on who reports the wait, however late the wait reads the row.
    is_long: bool = False

    @property
    def until_text(self) -> str:
        """The resume time in words."""
        return self.until.strftime("%Y-%m-%d %H:%M UTC")

    @property
    def summary(self) -> str:
        """Why the turn waits and until when, in one sentence."""
        return f"Waiting until {self.until_text} because {_REASON_TEXT[self.reason]}."

    @property
    def recommended_action(self) -> str:
        """The concrete choices of the agent that controls the work."""
        wait = f"wait: the turn resumes by itself at {self.until_text}"
        if not self.is_long or self.reason == "executor_unavailable":
            return wait
        return (
            f"{wait}; or continue now on another model: agent_conversation_interrupt, then "
            "agent_conversation_set_profile with a profile whose model this does not affect, "
            "then agent_conversation_send to continue the work"
        )

    def payload(self) -> dict[str, Any]:
        """The wait as managed-conversation tools report it."""
        return {
            "turn_id": self.turn_id,
            "reason": self.reason,
            "until": self.until.isoformat(),
            "provider_id": self.provider_id,
            "model": self.model,
            "summary": self.summary,
        }


def is_long_park(retry_after_seconds: Any) -> bool:
    """Whether a turn parked for this long is worth telling its controller about."""
    return isinstance(retry_after_seconds, int | float) and retry_after_seconds > LONG_PARK_SECONDS


def parked_turn_of(row: DirectTurnRequestRow | None) -> ParkedTurn | None:
    """The wait of a parked turn, or ``None`` when it runs, is due or has ended."""
    if (
        row is None
        or row.status != DirectTurnStatus.RECOVERABLE.value
        or row.cancel_requested_at is not None
        or row.next_attempt_at is None
    ):
        return None
    until = _utc(row.next_attempt_at)
    if until <= datetime.now(UTC):
        return None
    outcome = row.outcome if isinstance(row.outcome, dict) else {}
    raw_target = outcome.get("retry_target")
    target = raw_target if isinstance(raw_target, dict) else {}
    return ParkedTurn(
        conversation_id=row.conversation_id,
        turn_id=row.turn_id,
        attempt=row.attempt_count,
        reason=(
            _REASON_BY_CATEGORY.get(str(target.get("reason_class")))
            or _REASON_BY_INTERRUPTION.get(str(outcome.get("interruption_reason")))
            or "other"
        ),
        until=until,
        provider_id=_text(target.get("provider_id")),
        model=_text(target.get("model")),
        is_long=is_long_park(outcome.get("retry_after_seconds")),
    )


async def load_parked_turns(
    db: AsyncSession, conversation_ids: Iterable[str]
) -> dict[str, ParkedTurn]:
    """The parked turn at the head of each conversation that has one."""
    ids = list(conversation_ids)
    if not ids:
        return {}
    rows = await db.scalars(
        select(DirectTurnRequestRow)
        .where(
            DirectTurnRequestRow.conversation_id.in_(ids),
            DirectTurnRequestRow.status == DirectTurnStatus.RECOVERABLE.value,
            DirectTurnRequestRow.next_attempt_at.is_not(None),
        )
        .order_by(DirectTurnRequestRow.admission_order)
        # Callers can hold an older copy of the row in this session.
        .execution_options(populate_existing=True)
    )
    parked: dict[str, ParkedTurn] = {}
    for row in rows:
        turn = parked_turn_of(row)
        if turn is not None:
            parked.setdefault(turn.conversation_id, turn)
    return parked


def parked_turn_follow_up_id(link: ManagedConversationLink, turn_id: str, attempt: int) -> str:
    """The identity of the notice for one park of a turn."""
    return build_follow_up_id(
        kind="parked_managed_turn",
        conversation_id=link.controller_conversation_id,
        parts={"link_id": link.link_id, "turn_id": turn_id, "attempt": attempt},
    )


def build_parked_turn_follow_up(link: ManagedConversationLink, parked: ParkedTurn) -> OtherFollowUp:
    """Tell the controller of ``link`` that its managed work waits.

    An ``other`` follow-up, a kind every controller replica parses.
    """
    return OtherFollowUp(
        follow_up_id=parked_turn_follow_up_id(link, parked.turn_id, parked.attempt),
        mode=FollowUpMode.INTEGRATE,
        origin_kind=FollowUpOriginKind.OTHER,
        relevance_hint=FollowUpRelevanceHint.SAME_THREAD,
        required_action=FollowUpRequiredAction.EXPLAIN_PAUSE,
        topic_ref=link.target_conversation_id,
        status=FollowUpStatus.PAUSED,
        title=truncate_follow_up_text(
            f"Agent work is waiting: {link.title or link.target_conversation_id}", max_chars=240
        )
        or "Agent work is waiting",
        summary=parked.summary,
        description=(
            "A managed agent work turn needs attention: it is parked, not failed. "
            f"Decide what to do: {parked.recommended_action}. "
            "agent_conversation_get shows the current state."
        ),
        metadata={
            PARKED_TURN_ID_KEY: parked.turn_id,
            PARKED_ATTEMPT_KEY: parked.attempt,
            "link_id": link.link_id,
            "target_agent_id": link.target_agent_id,
            "target_conversation_id": link.target_conversation_id,
            "waiting": parked.payload(),
        },
    )


async def parked_turn_follow_up_is_current(db: AsyncSession, follow_up: FollowUpMetadata) -> bool:
    """Whether the wait a notice reports still lasts; other follow-ups always pass."""
    if not isinstance(follow_up, OtherFollowUp):
        return True
    turn_id = follow_up.metadata.get(PARKED_TURN_ID_KEY)
    if not isinstance(turn_id, str):
        return True
    parked = parked_turn_of(
        await db.scalar(select(DirectTurnRequestRow).where(DirectTurnRequestRow.turn_id == turn_id))
    )
    return parked is not None and parked.attempt == follow_up.metadata.get(PARKED_ATTEMPT_KEY)


def parked_turn_follow_up_check(
    session_factory: async_sessionmaker[AsyncSession],
) -> Callable[[str, FollowUpMetadata], Awaitable[bool]]:
    """Admit a parked-turn notice only while the wait it reports lasts."""

    async def is_current(_conversation_id: str, follow_up: FollowUpMetadata) -> bool:
        async with session_factory() as db:
            return await parked_turn_follow_up_is_current(db, follow_up)

    return is_current
