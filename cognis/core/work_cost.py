"""Estimated cost of board work (docs/specs/work-board-v2.md §9).

A work item's cost is the sum of the historical USD valuations of the finished
Usage attempts recorded for its task (``usage_attempts.task_id``) or its managed
conversation (``usage_attempts.conversation_id``). It is an estimate from the
price list, never a bill. Unknown is never zero: when any finished attempt has no
current valuation (projection not ready, capture only), a valuation that is not
``complete`` (``unpriced``, or ``partial`` which would understate it) or a currency
other than USD, the cost is ``None``. Work with no attempts yet costs 0. Attempts
still in flight are not counted until they finish.

Accepted limits: attempts whose retained detail has expired no longer count, and a
conversation item counts only its own conversation, not conversations it delegated.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.usage.models import (
    UsageAttemptRow,
    UsageProjectionStateRow,
    UsageValuationRow,
)

CURRENCY: Final = "USD"


def _valued() -> Any:
    """The attempt has a complete USD valuation in its owner/day's active generation."""
    valuation = UsageValuationRow
    return and_(
        valuation.historical_status == "complete",
        valuation.historical_cost.is_not(None),
        valuation.currency == CURRENCY,
    )


async def _costs_by(db: AsyncSession, column: Any, ids: list[str]) -> dict[str, float | None]:
    if not ids:
        return {}
    row, state, valuation = UsageAttemptRow, UsageProjectionStateRow, UsageValuationRow
    valued = _valued()
    result = await db.execute(
        select(
            column,
            func.count(),
            func.sum(case((valued, 1), else_=0)),
            func.sum(case((valued, valuation.historical_cost), else_=None)),
        )
        .select_from(row)
        .outerjoin(
            state,
            and_(
                state.owner_key == row.owner_key,
                state.bucket_day == row.bucket_day,
                state.ready.is_(True),
                state.capture_only.is_(False),
            ),
        )
        .outerjoin(
            valuation,
            and_(
                valuation.owner_key == row.owner_key,
                valuation.bucket_day == row.bucket_day,
                valuation.generation == state.active_generation,
                valuation.source_kind == "attempt",
                valuation.source_id == row.attempt_id,
                valuation.fact_version == row.fact_version,
            ),
        )
        .where(column.in_(ids), row.finalized_at.is_not(None))
        .group_by(column)
    )
    costs: dict[str, float | None] = dict.fromkeys(ids, 0.0)
    for key, total, priced, amount in result.all():
        costs[str(key)] = (
            float(Decimal(amount or 0).quantize(Decimal("0.000001")))
            if int(total) == int(priced or 0)
            else None
        )
    return costs


async def task_costs(db: AsyncSession, task_ids: Iterable[str]) -> dict[str, float | None]:
    """Estimated USD cost per task ID; ``None`` when any finished attempt is unpriced."""
    return await _costs_by(db, UsageAttemptRow.task_id, sorted(set(task_ids)))


async def conversation_costs(
    db: AsyncSession, conversation_ids: Iterable[str]
) -> dict[str, float | None]:
    """Estimated USD cost per conversation ID, with the same rule as ``task_costs``."""
    return await _costs_by(db, UsageAttemptRow.conversation_id, sorted(set(conversation_ids)))
