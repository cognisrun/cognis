"""Shared schedule management helpers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from cognis.api.models import CreateScheduleRequest
from cognis.api.serializers import agent_to_response
from cognis.core.agent_profiles import resolve_agent_profile
from cognis.core.executor_rules import (
    ExecutorAudience,
    recorded_audience,
    with_recorded_audience,
)
from cognis.core.packages.ownership import ApplyClaim, OwnedByAppError, structure_owner
from cognis.models.agent import AgentDefinition
from cognis.models.workflow import CompletionDeliveryPolicy
from cognis.store.queries import create_schedule, get_agent, get_schedule

TRIGGER_LINEAGE_LIMIT = 20
# Schedule fields whose change moves its next fire.
_TIMING_FIELDS = frozenset(
    {"schedule_type", "cron_expr", "interval_seconds", "one_shot_at", "timezone", "enabled"}
)
_LINEAGE_ID = re.compile(r"(art|dlv)_[0-9a-f]{32}")
# What may change on an installed app's schedule outside its plan: whether it runs, and
# the bookkeeping and provenance every edit writes.
_OPERATIONAL_FIELDS = frozenset(
    {
        "enabled",
        "disabled_reason",
        "consecutive_errors",
        "consecutive_check_errors",
        "next_fire_at",
        "creation_origin",
        "configured_by_agent_id",
    }
)


def changes_definition(schedule: Any, fields: dict[str, Any]) -> bool:
    """Whether an edit changes more of a schedule than whether it runs."""

    def differs(name: str, value: Any) -> bool:
        before = getattr(schedule, name, None)
        if name == "trigger_lineages":
            return list(before or []) != list(value or [])
        return bool(before != value)

    return any(
        differs(name, value) for name, value in fields.items() if name not in _OPERATIONAL_FIELDS
    )


async def refuse_app_schedule_change(
    db: Any,
    existing: Any,
    fields: dict[str, Any] | None,
    apply_claim: ApplyClaim | None = None,
) -> None:
    """Refuse a change of an installed app's schedule other than pausing or resuming it.

    ``fields`` are the edit (None: deleting the schedule). Only the app's applier, with
    its ``apply_claim``, changes its definition (cron, workflow, inputs, delivery) or
    deletes it (``packages.ownership``). The schedule row is locked and read again
    first, and the edit compared with that row, not with what the caller read: adopting
    a schedule locks it too, so the check and an adoption never both commit unseen.
    """
    import sqlalchemy as sa

    from cognis.store.models import Schedule

    current = await db.scalar(
        sa.select(Schedule)
        .where(Schedule.schedule_id == existing.schedule_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if current is None:
        return

    if fields is not None and not changes_definition(current, fields):
        return
    owner = await structure_owner(db, ("schedule",), current.schedule_id, apply_claim)
    if owner is not None:
        raise OwnedByAppError(owner)


def timing_changed(existing: Any, fields: dict[str, Any]) -> bool:
    """Whether an update of ``existing`` changes when it fires.

    Clients resend unchanged timing with other edits; only a different value
    counts. Call before applying ``fields``.
    """

    def comparable(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value

    return any(
        comparable(fields[name]) != comparable(getattr(existing, name))
        for name in _TIMING_FIELDS & fields.keys()
    )


def next_fire_for_update(existing: Any, fields: dict[str, Any]) -> datetime | None:
    """The next fire of ``existing`` after a timing edit, committed with the edit.

    Committing both together means no fire is claimed against the previous
    time once the new timing is visible.
    """
    if fields.get("enabled", existing.enabled) is False:
        return None

    from cognis.core.scheduler import Scheduler

    schedule_type = fields.get("schedule_type", existing.schedule_type)
    last_fired_at = existing.last_fired_at
    if schedule_type == "one_shot" and (
        fields.get("schedule_type") == "one_shot" or "one_shot_at" in fields
    ):
        last_fired_at = None

    temp = type(
        "_S",
        (),
        {
            "schedule_type": schedule_type,
            "cron_expr": fields.get("cron_expr", existing.cron_expr),
            "interval_seconds": fields.get("interval_seconds", existing.interval_seconds),
            "one_shot_at": fields.get("one_shot_at", existing.one_shot_at),
            "timezone": fields.get("timezone", existing.timezone),
            "last_fired_at": last_fired_at,
        },
    )()
    sched_inst = Scheduler.__new__(Scheduler)
    return sched_inst._compute_next_fire(temp, datetime.now(UTC))


async def validated_trigger_lineages(
    db: Any,
    lineages: list[str] | None,
    *,
    schedule_type: str,
    precheck: bool,
    owner_email: str,
    agent_id: str,
) -> list[str] | None:
    """Validate a schedule's artifact triggers; None when it has none.

    A trigger requests the schedule's precheck, so triggers need one. Each
    lineage must be readable by the schedule's agent for its owner, the same
    authority its precheck reads with. A ``trigger`` schedule fires only on
    its triggers and precheck wake times, so it needs at least one.
    """
    from sqlalchemy import select

    from cognis.core.artifact_access import readable_artifact_ids, readable_deliverable_ids
    from cognis.store.models import ArtifactRecordRow, DeliverableRow

    unique = list(dict.fromkeys(lineages or []))
    if schedule_type == "trigger" and not unique:
        raise ValueError("trigger schedules need trigger_lineages")
    if not unique:
        return None
    if not precheck:
        raise ValueError("trigger_lineages require precheck")
    if schedule_type == "one_shot":
        raise ValueError("one_shot schedules cannot have trigger_lineages")
    if len(unique) > TRIGGER_LINEAGE_LIMIT:
        raise ValueError(f"At most {TRIGGER_LINEAGE_LIMIT} trigger_lineages are allowed")
    invalid = [lineage for lineage in unique if not _LINEAGE_ID.fullmatch(lineage)]
    if invalid:
        raise ValueError(f"Not an artifact or deliverable lineage ID: {invalid[0]}")
    readable = await readable_artifact_ids(
        db,
        [lineage for lineage in unique if lineage.startswith("art_")],
        owner_email=owner_email,
        agent_id=agent_id,
    ) | await readable_deliverable_ids(
        db,
        [lineage for lineage in unique if lineage.startswith("dlv_")],
        owner_email=owner_email,
        agent_id=agent_id,
    )
    unreadable = [lineage for lineage in unique if lineage not in readable]
    if unreadable:
        raise ValueError(f"Lineage not found: {unreadable[0]}")
    # A revision ID names its document: store the lineage its changes carry.
    roots = dict(
        (
            await db.execute(
                select(ArtifactRecordRow.artifact_id, ArtifactRecordRow.lineage_id).where(
                    ArtifactRecordRow.artifact_id.in_(unique)
                )
            )
        ).all()
    ) | dict(
        (
            await db.execute(
                select(DeliverableRow.deliverable_id, DeliverableRow.lineage_id).where(
                    DeliverableRow.deliverable_id.in_(unique)
                )
            )
        ).all()
    )
    return list(dict.fromkeys(roots.get(lineage) or lineage for lineage in unique))


async def write_schedule_update(
    db: Any,
    existing: Any,
    fields: dict[str, Any],
    *,
    owner_email: str,
    apply_claim: ApplyClaim | None = None,
) -> Any:
    """Write one validated edit of ``existing`` in the caller's transaction.

    Adds what the edit implies: validated trigger lineages, the disabled
    bookkeeping of an enable or disable, a cleared agent profile when the agent
    changes without one, and the next fire when the timing changes. Raises
    ``ValueError`` for an invalid edit, ``OwnedByAppError`` for an installed app's
    schedule (only turning it on or off is allowed without its ``apply_claim``). The
    caller commits, then calls :func:`schedule_update_committed`.
    """
    from cognis.store.queries import update_schedule

    fields = dict(fields)
    if isinstance(fields.get("task_template"), dict):
        # Whom the schedule works for is not part of an edit.
        fields["task_template"] = with_recorded_audience(
            fields["task_template"], recorded_audience(existing.task_template)
        )
    fields["trigger_lineages"] = await validated_trigger_lineages(
        db,
        fields.get("trigger_lineages", existing.trigger_lineages),
        schedule_type=fields.get("schedule_type") or existing.schedule_type,
        precheck=bool(fields.get("precheck", existing.precheck)),
        owner_email=owner_email,
        agent_id=fields.get("agent_id") or existing.agent_id,
    )
    if fields.get("enabled") is False:
        fields["disabled_reason"] = "disabled_by_user"
    elif fields.get("enabled") is True:
        fields["disabled_reason"] = None
        fields["consecutive_errors"] = 0
        fields["consecutive_check_errors"] = 0
    if fields.get("agent_id") is not None and "agent_profile_id" not in fields:
        fields["agent_profile_id"] = None
    if timing_changed(existing, fields):
        fields["next_fire_at"] = next_fire_for_update(existing, fields)
    # What will be written, implied fields included.
    await refuse_app_schedule_change(db, existing, fields, apply_claim)
    return await update_schedule(db, existing.schedule_id, **fields)


async def schedule_update_committed(
    *,
    scheduler: Any,
    notification_service: Any,
    schedule_id: str,
    owner_email: str,
    disabled: bool,
) -> None:
    """Side effects of a committed schedule edit.

    The edit committed its next fire, so the timer only re-evaluates; a
    disabled schedule's pending notifications are resolved.
    """
    if scheduler is not None:
        scheduler.wake()
    if disabled and notification_service is not None:
        await notification_service.resolve_schedule_action(
            schedule_id, user_email=owner_email, reason="schedule_decommissioned"
        )


async def update_user_schedule(
    *,
    session_factory: Any,
    scheduler: Any,
    notification_service: Any,
    owner_email: str,
    schedule_id: str,
    prepare: Callable[[Any, Any], Awaitable[dict[str, Any]]],
    fence: Callable[[Any], Awaitable[None]] | None = None,
    apply_claim: ApplyClaim | None = None,
) -> Any:
    """Update one of the owner's schedules under its row lock.

    ``fence(db)`` runs first in the update's transaction, before the schedule row
    is locked (callers lock rows that come earlier in the lock order there).
    ``prepare(db, row)`` runs on the locked row and returns the fields to change;
    either may raise to keep the row. Raises ``LookupError`` when the owner has no
    such schedule and ``ValueError`` for an invalid edit.
    """
    import sqlalchemy as sa

    from cognis.store.models import Schedule

    async with session_factory() as db:
        if fence is not None:
            await fence(db)
        existing = await db.scalar(
            sa.select(Schedule)
            .where(Schedule.schedule_id == schedule_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing is None or existing.created_by != owner_email:
            raise LookupError("Schedule not found")
        fields = await prepare(db, existing)
        row = await write_schedule_update(
            db, existing, fields, owner_email=owner_email, apply_claim=apply_claim
        )
        await db.commit()
    await schedule_update_committed(
        scheduler=scheduler,
        notification_service=notification_service,
        schedule_id=schedule_id,
        owner_email=owner_email,
        disabled=fields.get("enabled") is False,
    )
    return row


async def delete_user_schedule(
    *,
    session_factory: Any,
    scheduler: Any,
    notification_service: Any,
    owner_email: str,
    schedule_id: str,
    check: Callable[[Any, Any], Awaitable[None]] | None = None,
    fence: Callable[[Any], Awaitable[None]] | None = None,
    apply_claim: ApplyClaim | None = None,
) -> None:
    """Delete one of the owner's schedules.

    ``fence(db)`` runs first in the delete's transaction, before the row is
    locked; ``check(db, row)`` runs on the locked row before it goes. Either may
    raise to keep it. Raises ``LookupError`` when the owner has no such schedule,
    ``OwnedByAppError`` for an installed app's schedule without its ``apply_claim``.
    Running tasks of the schedule finish on their own.
    """
    import sqlalchemy as sa

    from cognis.store.models import Schedule
    from cognis.store.queries import delete_schedule

    async with session_factory() as db:
        if fence is not None:
            await fence(db)
        existing = await db.scalar(
            sa.select(Schedule)
            .where(Schedule.schedule_id == schedule_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing is None or existing.created_by != owner_email:
            raise LookupError("Schedule not found")
        await refuse_app_schedule_change(db, existing, None, apply_claim)
        if check is not None:
            await check(db, existing)
        await delete_schedule(db, schedule_id)
        await db.commit()
    if notification_service is not None:
        await notification_service.resolve_schedule_action(
            schedule_id, user_email=owner_email, reason="schedule_deleted"
        )
    if scheduler is not None:
        scheduler.wake()


async def create_user_schedule(
    *,
    session_factory: Any,
    scheduler: Any,
    workflow_registry: Any,
    owner_email: str,
    payload: dict[str, Any],
    creation_origin: str,
    configured_by_agent_id: str | None,
    schedule_id: str | None = None,
    project_id: str | None = None,
    fence: Callable[[Any], Awaitable[None]] | None = None,
    audience: Collection[ExecutorAudience] = (),
) -> Any:
    """Create a user-owned schedule after validation.

    ``project_id`` puts it in a project; the caller has checked the owner's access.
    ``audience`` names the outside people for whom an agent's turn creates it.

    ``configured_by_agent_id`` names the agent that configured it (None for the
    owner). ``schedule_id`` is a caller-chosen identity; ``fence(db)`` runs in the
    creating transaction and may raise to abort it.
    """

    try:
        request_model = CreateScheduleRequest.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc

    async with session_factory() as db:
        agent = await get_agent(db, request_model.agent_id)
        if agent is None or agent.owner_email != owner_email:
            raise ValueError("Agent not found")
        if request_model.agent_profile_id is not None:
            agent_definition = AgentDefinition.model_validate(agent_to_response(agent).model_dump())
            try:
                resolve_agent_profile(
                    agent_definition,
                    request_model.agent_profile_id,
                    source="api",
                )
            except ValueError as exc:
                raise ValueError(str(exc)) from exc

    workflow_id = request_model.workflow_id
    if request_model.precheck and not workflow_id:
        raise ValueError("precheck requires a workflow_id")
    async with session_factory() as db:
        trigger_lineages = await validated_trigger_lineages(
            db,
            request_model.trigger_lineages,
            schedule_type=request_model.schedule_type,
            precheck=request_model.precheck,
            owner_email=owner_email,
            agent_id=request_model.agent_id,
        )
    if isinstance(workflow_id, str) and workflow_id.strip():
        workflow = await workflow_registry.get(
            workflow_id, owner_email=owner_email, include_disabled=True, project_id=project_id
        )
        if workflow is None:
            raise ValueError("Workflow not found")
        if str(getattr(workflow, "lifecycle", "persistent")) != "persistent":
            raise ValueError("Schedules require a persistent workflow")

    if request_model.schedule_type == "cron" and request_model.cron_expr:
        try:
            from croniter import croniter

            croniter(str(request_model.cron_expr))
        except (ValueError, KeyError) as exc:
            raise ValueError(f"Invalid cron expression: {exc}") from exc

    now = datetime.now(UTC)
    temp_sched = type(
        "_S",
        (),
        {
            "schedule_type": request_model.schedule_type,
            "cron_expr": request_model.cron_expr,
            "interval_seconds": request_model.interval_seconds,
            "one_shot_at": request_model.one_shot_at,
            "timezone": request_model.timezone,
            "last_fired_at": None,
        },
    )()
    scheduler_instance = scheduler
    if scheduler_instance is None:
        from cognis.core.scheduler import Scheduler

        scheduler_instance = Scheduler.__new__(Scheduler)
    next_fire = scheduler_instance._compute_next_fire(temp_sched, now)

    CompletionDeliveryPolicy(
        completion_mode_family=request_model.completion_mode_family,
        allow_silent_completion=bool(request_model.allow_silent_completion),
        on_finish_instructions=request_model.on_finish_instructions,
    )
    task_template = dict(request_model.task_template)
    if request_model.session_policy:
        task_template["session_policy"] = request_model.session_policy.model_dump()
    task_template = with_recorded_audience(task_template, audience)

    async with session_factory() as db:
        if fence is not None:
            await fence(db)
        created_row = await create_schedule(
            db,
            schedule_id=schedule_id,
            name=request_model.name,
            description=request_model.description,
            schedule_type=request_model.schedule_type,
            cron_expr=request_model.cron_expr,
            interval_seconds=request_model.interval_seconds,
            one_shot_at=request_model.one_shot_at,
            timezone=request_model.timezone,
            agent_id=request_model.agent_id,
            agent_profile_id=request_model.agent_profile_id,
            workflow_id=request_model.workflow_id,
            project_id=project_id,
            task_template=task_template,
            enabled=bool(request_model.enabled),
            max_concurrent_runs=int(request_model.max_concurrent_runs),
            delete_after_run=bool(request_model.delete_after_run),
            completion_mode_family=request_model.completion_mode_family,
            allow_silent_completion=bool(request_model.allow_silent_completion),
            on_finish_instructions=request_model.on_finish_instructions,
            interaction_mode_override=request_model.interaction_mode_override,
            next_fire_at=next_fire,
            created_by=owner_email,
            creation_origin=creation_origin,
            configured_by_agent_id=configured_by_agent_id,
            precheck=request_model.precheck,
            trigger_lineages=trigger_lineages,
        )
        await db.commit()
        row = await get_schedule(db, created_row.schedule_id)

    if scheduler is not None and row is not None:
        await scheduler.notify_schedule_changed(row.schedule_id)
    return row
