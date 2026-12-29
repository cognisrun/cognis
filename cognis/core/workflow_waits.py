"""Workflow ``wait`` steps: the durable pause record and its one resolution.

Contract: docs/specs/work-board-v2.md §5; engine behavior in
docs/specs/14-workflow-engine.md ("Wait steps").

Entering a wait step pauses the task (``pending_pause_type="watch"``) and records
``runtime_info["wait"]`` on the step's run: ``key``, ``generation`` (the ordinal of
that step's runs in the task, so it grows on every entry), ``until_text``,
``deadline`` and ``on_timeout``. No agent turn runs and nothing waits in memory.

``resolve_wait`` is the only writer of an outcome. One transaction locks the task
row, writes ``runtime_info["wait"]["resolution"]`` on the paused run and moves the
task from ``paused`` to ``ready`` with compare-and-set predicates, so concurrent
resumes and the timeout reconciler on any replica settle a wait exactly once. The
queue claims the ready task like any other and the engine consumes the resolution;
a resolution that already exists answers a repeated call without a new
continuation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.logging import get_logger
from cognis.store.models import StepRun, Task

logger = get_logger(__name__)

WaitOutcome = Literal["met", "failed", "timeout"]
WATCH_PAUSE_TYPE: Final = "watch"
#: Upper bound of one reconciler pass; later expiries are found by the next pass.
EXPIRED_WAITS_PAGE = 200


class WaitEvidence(BaseModel):
    """One piece of evidence for an outcome: a link or an artifact, with a label."""

    model_config = {"extra": "forbid"}

    label: str = Field(min_length=1, max_length=200)
    url: str | None = Field(default=None, max_length=2048, pattern=r"^https?://\S+$")
    artifact_id: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")

    @model_validator(mode="after")
    def _exactly_one_target(self) -> WaitEvidence:
        if (self.url is None) == (self.artifact_id is None):
            raise ValueError("evidence needs exactly one of url or artifact_id")
        return self


class WaitResumeRequest(BaseModel):
    """Body of ``POST /api/v1/work-items/{id}/resume`` and the ``work_resume`` tool."""

    model_config = {"extra": "forbid"}

    key: str = Field(min_length=1, max_length=128)
    generation: int = Field(ge=1)
    outcome: Literal["met", "failed"]
    evidence: list[WaitEvidence] = Field(default_factory=list, max_length=10)


class WaitResumeError(Exception):
    """A resume the wait cannot take; ``status`` is the HTTP status it maps to."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class WaitResumeResult:
    """Outcome of one resume call."""

    task_id: str
    key: str
    generation: int
    outcome: str
    #: False when an earlier identical resolution already settled this wait.
    resumed: bool


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def wait_record(runtime_info: Any) -> dict[str, Any] | None:
    """The ``wait`` record of a step run's runtime info, when it has one."""

    record = runtime_info.get("wait") if isinstance(runtime_info, dict) else None
    return record if isinstance(record, dict) else None


async def wait_generation(db: AsyncSession, task_id: str, step_name: str) -> int:
    """Generation of a wait step's newest run: the ordinal of that run in the task.

    Every entry of the step (re-entry, retry, revision) creates a run, so the
    count of the step's runs grows with each entry and never repeats.
    """

    count = await db.scalar(
        select(func.count())
        .select_from(StepRun)
        .where(StepRun.task_id == task_id, StepRun.step_name == step_name)
    )
    return max(1, int(count or 0))


def watch_pause_payload(
    task_id: str, step_name: str, step_run_id: str, record: dict[str, Any]
) -> dict[str, Any]:
    """The task's ``pending_pause_payload`` while it waits; identity is the step run."""

    return {
        "pause_id": step_run_id,
        "task_id": task_id,
        "step_name": step_name,
        "step_run_id": step_run_id,
        "key": record["key"],
        "generation": record["generation"],
        "until_text": record["until_text"],
        "since": record["opened_at"],
        "deadline": record["deadline"],
        "on_timeout": record["on_timeout"],
    }


async def _settled_wait(
    db: AsyncSession, task_id: str, key: str, generation: int
) -> dict[str, Any] | None:
    """The recorded resolution of this task's wait ``(key, generation)``, if any."""

    runs = await db.scalars(
        select(StepRun).where(StepRun.task_id == task_id, StepRun.step_type == "wait")
    )
    for run in runs:
        record = wait_record(run.runtime_info)
        if (
            record is not None
            and record.get("key") == key
            and record.get("generation") == generation
            and isinstance(record.get("resolution"), dict)
        ):
            return dict(record["resolution"])
    return None


async def resolve_wait(
    session_factory: Any,
    *,
    task_id: str,
    key: str,
    generation: int,
    outcome: WaitOutcome,
    evidence: list[WaitEvidence] | None = None,
    resolved_by: str,
    now: datetime | None = None,
) -> WaitResumeResult:
    """Settle one wait of ``task_id`` once; see the module docstring.

    Raises ``WaitResumeError`` 404 when the task does not exist and 409 when the
    task does not wait on ``(key, generation)`` and never resolved it
    (``stale_wait``), or resolved it with another outcome (``wait_already_resolved``).
    Authority is the caller's check; this function trusts it.
    """

    resolved_at = _utc(now or datetime.now(UTC))
    resolution = {
        "outcome": outcome,
        "evidence": [item.model_dump(mode="json", exclude_none=True) for item in evidence or []],
        "resolved_at": wait_timestamp(resolved_at),
        "resolved_by": resolved_by,
    }
    async with session_factory() as db:
        task = (
            await db.execute(
                select(Task)
                .where(Task.task_id == task_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if task is None:
            raise WaitResumeError(404, "not_found", "Work item not found")
        state = dict(task.workflow_state or {})
        payload = state.get("pending_pause_payload") or {}
        waiting = (
            task.status == "paused"
            and state.get("pending_pause_type") == WATCH_PAUSE_TYPE
            and isinstance(payload, dict)
            and payload.get("key") == key
            and payload.get("generation") == generation
        )
        run = (
            await db.get(StepRun, str(payload.get("step_run_id")), with_for_update=True)
            if waiting
            else None
        )
        record = wait_record(run.runtime_info) if run is not None else None
        if (
            run is not None
            and record is not None
            and run.task_id == task_id
            and run.status == "paused"
            and record.get("key") == key
            and record.get("generation") == generation
            and record.get("resolution") is None
        ):
            runtime = dict(run.runtime_info or {})
            runtime["wait"] = {**record, "resolution": resolution}
            # Both writes are compare-and-set: a concurrent resolver that read the
            # same pause (SQLite has no row lock) changes no row and falls through.
            settled_run = await db.execute(
                update(StepRun)
                .where(StepRun.step_run_id == run.step_run_id, StepRun.status == "paused")
                .values(runtime_info=runtime, updated_at=resolved_at)
            )
            state["version"] = int(state.get("version") or 0) + 1
            moved = await db.execute(
                update(Task)
                .where(
                    Task.task_id == task_id,
                    Task.status == "paused",
                    Task.attempt_number == task.attempt_number,
                    Task.workflow_state["pending_pause_payload"]["pause_id"].as_string()
                    == run.step_run_id,
                    func.coalesce(Task.workflow_state["version"].as_integer(), 0)
                    == state["version"] - 1,
                )
                .values(status="ready", workflow_state=state, updated_at=resolved_at)
            )
            if int(getattr(settled_run, "rowcount", 0) or 0) == 1 and (
                int(getattr(moved, "rowcount", 0) or 0) == 1
            ):
                await db.commit()
                logger.info(
                    "workflow: wait resolved",
                    extra={
                        "extra_data": {
                            "task_id": task_id,
                            "step_run_id": run.step_run_id,
                            "generation": generation,
                            "outcome": outcome,
                            "resolved_by_kind": resolved_by.split(":", 1)[0],
                        }
                    },
                )
                return WaitResumeResult(task_id, key, generation, outcome, resumed=True)
            await db.rollback()
        prior = await _settled_wait(db, task_id, key, generation)
        await db.rollback()
    if prior is None:
        raise WaitResumeError(
            409, "stale_wait", "The work does not wait on this key and generation"
        )
    if prior.get("outcome") != outcome:
        raise WaitResumeError(
            409, "wait_already_resolved", "This wait already ended with another outcome"
        )
    return WaitResumeResult(task_id, key, generation, outcome, resumed=False)


@dataclass(frozen=True, slots=True)
class ExpiredWait:
    """A wait whose deadline passed while its task still waits."""

    task_id: str
    key: str
    generation: int


def wait_timestamp(value: datetime) -> str:
    """The stored form of a wait time: fixed-width UTC ISO 8601, so text order is time order."""

    return _utc(value).isoformat(timespec="microseconds")


async def expired_waits(
    session_factory: Any, *, now: datetime, limit: int = EXPIRED_WAITS_PAGE
) -> list[ExpiredWait]:
    """Paused waits whose deadline is at or before ``now``, earliest deadline first."""

    deadline_text = Task.workflow_state["pending_pause_payload"]["deadline"].as_string()
    async with session_factory() as db:
        rows = (
            await db.execute(
                select(Task.task_id, Task.workflow_state)
                .where(
                    Task.status == "paused",
                    Task.workflow_state["pending_pause_type"].as_string() == WATCH_PAUSE_TYPE,
                    deadline_text <= wait_timestamp(now),
                )
                .order_by(deadline_text.asc(), Task.task_id.asc())
                .limit(limit)
            )
        ).all()
    expired: list[ExpiredWait] = []
    for task_id, state in rows:
        payload = (state or {}).get("pending_pause_payload") or {}
        try:
            deadline = _utc(datetime.fromisoformat(str(payload["deadline"])))
            key = str(payload["key"])
            generation = int(payload["generation"])
        except (KeyError, TypeError, ValueError):
            logger.warning(
                "workflow: wait pause without a readable deadline",
                extra={"extra_data": {"task_id": task_id}},
            )
            continue
        if deadline <= _utc(now):
            expired.append(ExpiredWait(task_id, key, generation))
    return expired


async def resume_from_workflow(
    session_factory: Any,
    task_queue: Any,
    *,
    caller_task_id: str | None,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """The ``work_resume`` tool: a workflow step ends another task's wait.

    Arguments are already schema-validated. Raises ``WaitResumeError`` (403 when
    the calling task may not resume the target, the same for an unknown item so
    the answer does not tell other owners' work apart).
    """

    work_id = str(arguments["work_id"])
    try:
        request = WaitResumeRequest.model_validate(
            {key: value for key, value in arguments.items() if key != "work_id"}
        )
    except ValidationError as exc:
        raise WaitResumeError(422, "invalid_arguments", str(exc.errors()[0]["msg"])) from exc
    if not work_id.startswith("task:"):
        raise WaitResumeError(422, "invalid_arguments", "Only a task (task:<id>) waits on a key")
    task_id = work_id.removeprefix("task:")
    async with session_factory() as db:
        target = await db.get(Task, task_id)
        authorized = target is not None and await tool_resume_authorized(db, caller_task_id, target)
    if not authorized:
        raise WaitResumeError(
            403,
            "forbidden",
            "Only a workflow of the same owner, app or document and project resumes this work",
        )
    result = await task_queue.resume_wait(
        task_id,
        key=request.key,
        generation=request.generation,
        outcome=request.outcome,
        evidence=request.evidence,
        resolved_by=f"task:{caller_task_id}",
    )
    return {
        "status": "ok",
        "work_id": f"task:{task_id}",
        "key": result.key,
        "generation": result.generation,
        "outcome": result.outcome,
        "resumed": result.resumed,
    }


async def tool_resume_authorized(
    db: AsyncSession, caller_task_id: str | None, target: Task
) -> bool:
    """Whether a workflow step of ``caller_task_id`` may resume ``target``'s wait.

    The calling task has the same owner, its origin is the same package
    configuration or document lineage as the target's, and both run in the same
    project (docs/specs/work-board-v2.md §5).
    """

    if not caller_task_id:
        return False
    caller = await db.get(Task, caller_task_id)
    return bool(
        caller is not None
        and caller.created_by == target.created_by
        and caller.origin_type in {"app", "document"}
        and caller.origin_type == target.origin_type
        and caller.origin_id is not None
        and caller.origin_id == target.origin_id
        and caller.project_id == target.project_id
    )
