"""Stage projection of a task: ``WorkItem.stages`` (docs/specs/work-board-v2.md §7).

Computed on read from the task's effective workflow definition (steps that
declare ``stage``) and its step runs; there is no table. Stage metadata never
changes execution.

Step run status → stage state, for the latest run of a step:

| Step run status | Stage state |
| --- | --- |
| no run yet, ``pending`` | ``pending`` |
| ``running``, ``evaluating``, ``rejected`` | ``running`` |
| ``paused`` | ``waiting`` (what it waits for is ``WorkItem.waiting``) |
| ``approved`` | ``done`` |
| ``failed`` | ``failed`` |
| ``skipped`` | ``skipped`` |
| ``cancelled`` | ``cancelled`` |
| ``superseded`` | ignored |

The latest run of a step is its newest generation: highest task attempt, then
highest run attempt, then newest start; superseded runs are ignored. A stage
takes the state of its latest member step in workflow order that has a run;
with none it is ``pending``. ``started_at`` is the earliest start among those
runs, ``finished_at`` the completion of the chosen run once its state is
terminal. The owner is ``owner_hint``, else agent for agent, communication and
action stages, person for gates, other for watches; an agent owner is the agent
of the stage's last ``run`` step (``agent_override``, else the task's agent).
Evidence comes from the member runs' ``outputs.evidence`` and is shown to the
task owner only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import StepRun, Task

StageState = Literal["pending", "running", "waiting", "done", "failed", "skipped", "cancelled"]

_RUN_STATE: dict[str, StageState] = {
    "pending": "pending",
    "running": "running",
    "evaluating": "running",
    "rejected": "running",
    "paused": "waiting",
    "approved": "done",
    "failed": "failed",
    "skipped": "skipped",
    "cancelled": "cancelled",
}
_TERMINAL_STATES = frozenset({"done", "failed", "skipped", "cancelled"})
_DEFAULT_OWNER: dict[str, Literal["agent", "person", "other"]] = {
    "agent": "agent",
    "communication": "agent",
    "action": "agent",
    "gate": "person",
    "watch": "other",
}
_EVIDENCE_LIMIT = 10
_URL = re.compile(r"^https?://\S+$")
_EPOCH = datetime.min.replace(tzinfo=UTC)


class WorkItemStageEvidence(BaseModel):
    """A link or an artifact a stage produced."""

    label: str
    url: str | None = None
    artifact_id: str | None = None


class WorkItemStageOwner(BaseModel):
    """Who carries a stage: an agent (with its ID), the person, or someone else."""

    kind: Literal["agent", "person", "other"]
    id: str | None = None


class WorkItemStage(BaseModel):
    """One stage of the work's pipeline."""

    id: str
    label: str
    kind: Literal["agent", "gate", "watch", "communication", "action"]
    state: StageState
    owner: WorkItemStageOwner
    started_at: datetime | None = None
    finished_at: datetime | None = None
    evidence: list[WorkItemStageEvidence] = Field(default_factory=list)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _steps(workflow_state: dict[str, Any] | None) -> list[Any]:
    definition = (workflow_state or {}).get("effective_workflow_definition") or {}
    steps = definition.get("steps") if isinstance(definition, dict) else None
    return steps if isinstance(steps, list) else []


def has_stages(workflow_state: dict[str, Any] | None) -> bool:
    """Whether the task's effective definition declares any stage."""

    return any(
        isinstance(step, dict) and isinstance(step.get("stage"), dict)
        for step in _steps(workflow_state)
    )


async def load_stage_runs(db: AsyncSession, tasks: Iterable[Task]) -> dict[str, list[StepRun]]:
    """Step runs of the tasks whose workflow declares stages, by task ID."""

    ids = [task.task_id for task in tasks if has_stages(task.workflow_state)]
    runs: dict[str, list[StepRun]] = {task_id: [] for task_id in ids}
    if not ids:
        return runs
    for run in await db.scalars(select(StepRun).where(StepRun.task_id.in_(ids))):
        runs[run.task_id].append(run)
    return runs


def _evidence(run: StepRun) -> list[WorkItemStageEvidence]:
    output = run.output if isinstance(run.output, dict) else {}
    outputs = output.get("outputs")
    raw = outputs.get("evidence") if isinstance(outputs, dict) else None
    items: list[WorkItemStageEvidence] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("label"), str):
            continue
        label = entry["label"][:200]
        url = entry.get("url")
        artifact_id = entry.get("artifact_id")
        if isinstance(url, str) and _URL.match(url):
            items.append(WorkItemStageEvidence(label=label, url=url))
        elif isinstance(artifact_id, str) and artifact_id:
            items.append(WorkItemStageEvidence(label=label, artifact_id=artifact_id))
    return items


def _generation(run: StepRun) -> tuple[int, int, datetime]:
    return (run.attempt_number or 1, run.attempt or 1, _utc(run.started_at) or _EPOCH)


def project_stages(
    task: Task, runs: Sequence[StepRun], *, include_evidence: bool
) -> list[WorkItemStage]:
    """The task's stages in workflow order; ``[]`` without stage metadata."""

    latest: dict[str, StepRun] = {}
    for run in runs:
        if run.status == "superseded" or run.superseded_by_step_run_id is not None:
            continue
        current = latest.get(run.step_name)
        if current is None or _generation(run) > _generation(current):
            latest[run.step_name] = run

    order: list[str] = []
    declared: dict[str, dict[str, Any]] = {}
    members: dict[str, list[tuple[dict[str, Any], StepRun | None]]] = {}
    for step in _steps(task.workflow_state):
        stage = step.get("stage") if isinstance(step, dict) else None
        if not isinstance(stage, dict) or not isinstance(stage.get("id"), str):
            continue
        stage_id = stage["id"]
        if stage_id not in declared:
            order.append(stage_id)
            declared[stage_id] = stage
            members[stage_id] = []
        members[stage_id].append((step, latest.get(str(step.get("name")))))

    projected: list[WorkItemStage] = []
    for stage_id in order:
        stage = declared[stage_id]
        kind = stage["kind"] if stage.get("kind") in _DEFAULT_OWNER else "agent"
        with_runs = [(step, run) for step, run in members[stage_id] if run is not None]
        chosen = with_runs[-1][1] if with_runs else None
        state: StageState = _RUN_STATE.get(chosen.status, "pending") if chosen else "pending"
        owner_kind = stage.get("owner_hint") or _DEFAULT_OWNER[kind]
        # The agent is the one of the stage's last agent step, not of its gate or wait.
        agent_steps = [step for step, _run in members[stage_id] if step.get("type") == "run"]
        agent_id = (agent_steps[-1].get("agent_override") if agent_steps else None) or task.agent_id
        starts = [started for _step, run in with_runs if (started := _utc(run.started_at))]
        projected.append(
            WorkItemStage(
                id=stage_id,
                label=str(stage.get("label") or stage_id),
                kind=kind,
                state=state,
                owner=WorkItemStageOwner(
                    kind=owner_kind,
                    id=agent_id if owner_kind == "agent" else None,
                ),
                started_at=min(starts) if starts else None,
                finished_at=_utc(chosen.completed_at)
                if chosen is not None and state in _TERMINAL_STATES
                else None,
                evidence=[item for _step, run in with_runs for item in _evidence(run)][
                    :_EVIDENCE_LIMIT
                ]
                if include_evidence
                else [],
            )
        )
    return projected
