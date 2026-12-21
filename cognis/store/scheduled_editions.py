"""Resolve the preceding Pulse from controller-owned fire records."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.models.deliverable import DeliverableRevisionError
from cognis.store.models import DeliverableRow, Schedule, ScheduleFireRow, StepRun


async def scheduled_pulse_target(
    session: AsyncSession, step_id: str, owner: str, agent: str | None
) -> str | None:
    """Serialize first publication per schedule before the usual lineage lock.

    Never accept a schedule ID from document metadata. The caller still authorizes
    the revision under the current execution fence; no schedule state is copied.
    """
    result = (
        await session.execute(
            select(ScheduleFireRow, StepRun)
            .join(StepRun, StepRun.task_id == ScheduleFireRow.task_id)
            .where(StepRun.step_run_id == step_id)
        )
    ).one_or_none()
    if not result:
        return None
    fire, step = result._tuple()
    schedule = await session.scalar(
        select(Schedule).where(Schedule.schedule_id == fire.schedule_id).with_for_update()
    )
    if schedule is None or schedule.created_by != owner or schedule.agent_id != agent:
        raise DeliverableRevisionError("schedule_scope_changed", "Schedule owner or agent changed.")
    previous = (
        await session.execute(
            select(DeliverableRow, ScheduleFireRow.scheduled_fire_at)
            .join(StepRun, StepRun.step_run_id == DeliverableRow.step_run_id)
            .join(ScheduleFireRow, ScheduleFireRow.task_id == StepRun.task_id)
            .where(
                ScheduleFireRow.schedule_id == fire.schedule_id,
                StepRun.step_name == step.step_name,
                DeliverableRow.status.in_(("approved", "delivered", "buffered")),
                DeliverableRow.render_metadata["pulse_schema"].as_string()
                == "cognis.rich.pulse.v3",
            )
            .order_by(
                ScheduleFireRow.scheduled_fire_at.desc(),
                DeliverableRow.revision.desc(),
                DeliverableRow.version.desc(),
            )
            .limit(1)
        )
    ).one_or_none()
    if previous is None:
        return None
    row, when = previous._tuple()
    if (
        row.owner_email != owner
        or row.owner_agent_id != agent
        or row.project_id != schedule.project_id
    ):
        raise DeliverableRevisionError(
            "schedule_scope_changed", "Scheduled document scope changed."
        )
    if row.step_run_id != step_id and (when >= fire.scheduled_fire_at or row.status == "buffered"):
        raise DeliverableRevisionError("schedule_conflict", "A newer or unfinished edition exists.")
    return row.deliverable_id
