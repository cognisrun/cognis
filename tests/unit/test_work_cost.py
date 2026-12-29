"""A work item's cost sums its valued Usage attempts; unknown is null, never 0."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from cognis.core.usage.projector import UsageProjector
from cognis.core.usage.service import UsageAccountingService
from cognis.core.work_cost import conversation_costs, task_costs
from cognis.models.usage import UsageAttemptFinalized
from cognis.store.database import create_engine
from cognis.store.usage.schema import ensure_usage_schema
from tests.usage_fixtures import finalized_attempt


@pytest.fixture
async def usage(tmp_path: Any) -> Any:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cost.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(ensure_usage_schema)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    projector = UsageProjector(sessions, controller_owner_id="projector")
    writer = UsageAccountingService(
        sessions, controller_owner_id="writer", projection_waker=projector.wake
    )
    await writer.start()
    yield sessions, writer, projector
    await writer.aclose()
    await projector.aclose()
    await engine.dispose()


def _attempt(
    n: int, *, task: str | None = None, conversation: str | None = None, cost: str | None
) -> UsageAttemptFinalized:
    data = finalized_attempt().model_dump()
    data["observation_id"] = f"observation_{n}"
    data["context"]["trace"].update(
        request_id=f"req_{n}", cycle_id=f"cycle_{n}", attempt_id=f"attempt_{n}"
    )
    data["context"]["started_at"] = datetime.now(UTC)
    data["context"]["attribution"]["resources"] = {
        "provenance": "controller",
        "task_id": task,
        "conversation_id": conversation,
    }
    data["usage"]["input_tokens"] = {"value": 1000, "status": "reported", "source": "provider"}
    data["usage"]["output_tokens"] = {"value": 100, "status": "reported", "source": "provider"}
    if cost is not None:
        # Provider-reported cost is a complete valuation without a price list.
        data["usage"]["provider_cost"] = {"amount": cost, "currency": "USD"}
    return UsageAttemptFinalized.model_validate(data)


@pytest.mark.asyncio
async def test_cost_is_the_sum_and_any_unpriced_attempt_makes_it_null(usage: Any) -> None:
    sessions, writer, projector = usage
    for event in (
        _attempt(1, task="task_priced", cost="0.125"),
        _attempt(2, task="task_priced", cost="0.25"),
        _attempt(3, task="task_mixed", cost="0.5"),
        # Tokens without any price: an unknown amount, not a free call.
        _attempt(4, task="task_mixed", cost=None),
        _attempt(5, conversation="conv_priced", cost="0.01"),
    ):
        assert writer.try_emit(event)
    await writer.drain()

    async with sessions() as db:
        # Finished but not valued yet: unknown.
        assert await task_costs(db, ["task_priced"]) == {"task_priced": None}

    while await projector.process_page():
        pass
    async with sessions() as db:
        assert await task_costs(db, ["task_priced", "task_mixed", "task_new"]) == {
            "task_priced": 0.375,
            "task_mixed": None,
            # Work without usage has cost nothing yet.
            "task_new": 0.0,
        }
        assert await conversation_costs(db, ["conv_priced"]) == {"conv_priced": 0.01}
