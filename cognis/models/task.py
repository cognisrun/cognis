"""Task and step-run domain models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, TypeGuard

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


class WorkAuthorization(BaseModel):
    """What the person allowed when board work started (docs/specs/work-board-v2.md §4, §9).

    ``stages`` are pipeline stage IDs that run without asking: a gate of such a
    stage passes as pre-authorized and its draft counts as approved. ``by`` is the
    person's email, or ``task:<id>`` for a workflow that started the work.
    ``text`` is the start sheet's instruction; agents read it, the engine does not.
    ``workflow_digest`` is the canonical digest of the workflow the person
    authorized; the stages apply only while the task runs exactly that definition.
    """

    stages: list[str] = Field(default_factory=list, max_length=12)
    by: str = Field(min_length=1, max_length=320)
    at: datetime
    pipeline: str | None = Field(default=None, max_length=64)
    text: str | None = Field(default=None, max_length=4000)
    workflow_digest: str | None = Field(default=None, max_length=128)


def work_started_by_task(started_by: Any) -> TypeGuard[str]:
    """Whether a workflow, not the person, started the work (``WorkAuthorization.by``)."""
    return isinstance(started_by, str) and started_by.startswith("task:")


def work_authorization_of(row: Any) -> WorkAuthorization | None:
    """The start authorization recorded on a task row, if the work has one."""
    value = getattr(row, "work_authorization", None)
    return WorkAuthorization.model_validate(value) if isinstance(value, dict) else None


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


#: Origins whose person controls the work from the document itself (a work board).
BOARD_ORIGIN_TYPES = frozenset({"app", "document"})


def board_controlled(link: Any) -> bool:
    """Whether a person controls a managed conversation link from a document or app.

    Such a link's controller conversation is only its place of record: no
    questions or approvals go into it, and results only when
    ``reports_to_controller``.
    """
    return getattr(link, "origin_type", None) in BOARD_ORIGIN_TYPES


def conversation_run_usable(link: Any) -> bool:
    """Whether a managed conversation can still take a turn from its controller's view.

    Every settled turn leaves the link ``completed``. For board work that means
    idle: only ``closed`` ends it. ``queries.conversation_run_usable_clause`` is
    the same rule in SQL.
    """
    if board_controlled(link):
        return bool(link.conversation_state != "closed")
    return bool(link.conversation_state == "open")


#: ``control_metadata.started_by`` of board work the document's chat started for the
#: owner. ``task:<id>`` is a workflow's start; without a value the person started it.
STARTED_BY_CHAT = "chat"


def reports_to_controller(link: Any) -> bool:
    """Whether the end of a link's turn is told to its controller conversation."""
    if not board_controlled(link):
        return True
    metadata = getattr(link, "control_metadata", None)
    return isinstance(metadata, dict) and metadata.get("started_by") == STARTED_BY_CHAT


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
    ``audience`` names the outside people the task works for (``core/executor_rules.py``),
    which decides its executors in every attempt.
    """
    data = result_data if isinstance(result_data, dict) else {}
    task_vars, audience = data.get("vars"), data.get("audience")
    return {
        **({"vars": task_vars} if isinstance(task_vars, dict) else {}),
        **({"audience": audience} if isinstance(audience, list) else {}),
    }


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
    work_authorization: WorkAuthorization | None = None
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
