from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from cognis.store.models import DeliverableRow, Schedule, ScheduleFireRow, StepRun
from cognis.store.queries import DeliverableRevisionError
from cognis.store.scheduled_editions import scheduled_pulse_target


@pytest.mark.asyncio
async def test_two_daily_fires_share_only_their_own_approved_document() -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        for model in (Schedule, ScheduleFireRow, StepRun, DeliverableRow):
            await conn.run_sync(model.__table__.create)
    owner = "alice@example.org"
    async with AsyncSession(engine) as db:
        db.add(
            Schedule(
                schedule_id="a", name="Brief", agent_id="editor", task_template={}, created_by=owner
            )
        )
        for day in (1, 2):
            db.add(
                ScheduleFireRow(
                    fire_id=f"fire{day}",
                    schedule_id="a",
                    task_id=f"task{day}",
                    scheduled_fire_at=datetime(2026, 1, day),
                )
            )
            db.add(
                StepRun(
                    step_run_id=f"step{day}",
                    task_id=f"task{day}",
                    step_name="publish",
                    step_type="agent",
                    agent_id="editor",
                )
            )
        await db.flush()
        assert await scheduled_pulse_target(db, "step1", owner, "editor") is None
        doc = DeliverableRow(
            step_run_id="step1",
            deliverable_id="first",
            storage_object_id="blob",
            content_mime="text/plain",
            content_hash="abc",
            owner_email=owner,
            owner_agent_id="editor",
            render_metadata={"pulse_schema": "cognis.rich.pulse.v3"},
            status="buffered",
        )
        db.add(doc)
        await db.flush()
        with pytest.raises(DeliverableRevisionError):
            await scheduled_pulse_target(db, "step2", owner, "editor")
        doc.status = "approved"
        await db.flush()
        assert await scheduled_pulse_target(db, "step2", owner, "editor") == "first"
        with pytest.raises(DeliverableRevisionError):
            await scheduled_pulse_target(db, "step2", owner, "other")
    await engine.dispose()
