"""Task and step-run domain models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from cognis.models.deliverable import Deliverable
from cognis.models.workflow import (
    CompletionDeliveryPolicy,
    SessionPolicy,
    StepEvaluation,
    StepOutput,
    WorkflowState,
)


class TaskStatus(StrEnum):
    """Task lifecycle states."""

    DRAFT = "draft"
    QUEUED = "queued"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepRunStatus(StrEnum):
    """Step run lifecycle states."""

    PENDING = "pending"
    RUNNING = "running"
    EVALUATING = "evaluating"
    APPROVED = "approved"
    REJECTED = "rejected"
    PAUSED = "paused"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    SUPERSEDED = "superseded"


class TaskDelivery(BaseModel):
    """How task results are delivered to the user."""

    mode: str = "preferred_channel"
    # same_conversation | specific_conversation | latest_active_for_agent
    # | preferred_channel | silent | in_app_notifications
    target: str | None = None


WorkOriginType = Literal["app", "document", "chat", "schedule", "task", "api"]


class WorkOrigin(BaseModel):
    """Where a piece of work started. Stamped by the server, never taken from a caller.

    ``id`` is the package configuration, document lineage, conversation, schedule
    or parent task; ``api`` work has none. ``anchor`` is a place inside the origin
    document: a comment thread ID or an action anchor (``action:<name>[:<key>]``).
    """

    type: WorkOriginType
    id: str | None = None
    anchor: str | None = None


class WorkExternal(BaseModel):
    """The external item (a PR, an issue, a ledger row) a piece of work is about."""

    system: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=512)
    url: str | None = Field(default=None, max_length=2048)
    title: str | None = Field(default=None, max_length=500)


def work_origin_of(row: Any) -> WorkOrigin | None:
    """The origin recorded on a task row, or None for work created before origins."""
    origin_type = getattr(row, "origin_type", None)
    if not origin_type:
        return None
    return WorkOrigin(
        type=origin_type,
        id=getattr(row, "origin_id", None),
        anchor=getattr(row, "origin_anchor", None),
    )


def work_external_of(row: Any) -> WorkExternal | None:
    """The external item recorded on a task or managed conversation link row."""
    system = getattr(row, "external_system", None)
    key = getattr(row, "external_key", None)
    if not system or not key:
        return None
    return WorkExternal(
        system=system,
        key=key,
        url=getattr(row, "external_url", None),
        title=getattr(row, "external_title", None),
    )


def validate_task_delivery(delivery: TaskDelivery, policy: CompletionDeliveryPolicy) -> None:
    """Validate destination and execution semantics before persistence."""
    if delivery.mode == "in_app_notifications" and policy.completion_mode_family != "direct":
        raise ValueError("in_app_notifications requires direct completion delivery")


def task_input_result_data(result_data: dict[str, Any] | None) -> dict[str, Any]:
    """The task inputs kept in ``result_data`` that every result rewrite must keep.

    ``vars`` (from the task's schedule) are inputs, not results: retries, reruns
    and the final result keep them so templates render the same ``vars.*``.
    """
    task_vars = result_data.get("vars") if isinstance(result_data, dict) else None
    return {"vars": task_vars} if isinstance(task_vars, dict) else {}


class TaskModel(BaseModel):
    """Durable work item visible in the kanban board."""

    task_id: str
    title: str
    description: str = ""
    expected_output: str | None = None
    status: TaskStatus = TaskStatus.DRAFT
    priority: int = 0
    created_by: str
    agent_id: str
    agent_profile_id: str | None = None
    created_by_agent_id: str | None = None
    creation_origin: str | None = None
    configured_by_agent_id: str | None = None
    source_type: str = "api"  # "chat" | "api" | "scheduler" | "webhook"
    source_ref: str | None = None
    source_session_id: str | None = None
    origin: WorkOrigin | None = None
    external: WorkExternal | None = None
    delivery: TaskDelivery = Field(default_factory=TaskDelivery)
    completion_delivery: CompletionDeliveryPolicy = Field(default_factory=CompletionDeliveryPolicy)
    interaction_mode_override: str | None = None
    step_profile_id: str | None = None
    escalation_timeout_seconds: int | None = Field(default=None, ge=1, le=86400, strict=True)
    session_policy: SessionPolicy = Field(default_factory=SessionPolicy)
    workflow_id: str | None = None
    project_id: str | None = None
    attempt_number: int = 1
    workspace_root: str | None = None
    working_directory: str | None = None
    workflow_state: WorkflowState | None = None
    active_executor_id: str | None = None
    active_executor_assigned_at: datetime | None = None
    active_executor_expires_at: datetime | None = None
    active_executor_source: str | None = None
    queue_name: str = "default"
    scheduled_for: datetime | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime | None = None
    result_summary: str | None = None
    result_data: dict[str, Any] | None = None
    applied_completion_mode: str | None = None
    applied_completion_reason: str | None = None


class StepRunModel(BaseModel):
    """Current execution state for one workflow step within a workflow run."""

    step_run_id: str
    task_id: str
    step_name: str
    step_type: str  # "run" | "gate"
    status: StepRunStatus = StepRunStatus.PENDING
    attempt: int = 1
    attempt_number: int = 1
    superseded_by_step_run_id: str | None = None
    agent_id: str
    agent_profile_id: str | None = None
    workspace_root: str | None = None
    working_directory: str | None = None
    session_id: str | None = None
    intaris_session_id: str | None = None
    deliverable_id: str | None = None
    require_deliverable: bool | None = None
    output: StepOutput | None = None
    evaluation: StepEvaluation | None = None
    deliverables: list[Deliverable] = Field(default_factory=list)
    todos: list[dict[str, Any]] = []
    started_at: datetime | None = None
    completed_at: datetime | None = None
