"""The authorization line of board work (docs/specs/work-board-v2.md §4, §9).

A start may name pipeline stages the person allows without asking. ``authorize_start``
checks them against the pipeline the start runs and builds the record stored on the
task (``tasks.work_authorization``, exposed as ``WorkItem.authorization``).
``stage_preauthorization`` is what the engine reads: a gate whose step belongs to an
authorized stage passes and its draft goes out as written, but only while the task
runs the exact workflow definition the start authorized (``workflow_digest``): a
later revision, or a task whose workflow was replaced, asks again. Nothing else in the
record (the start sheet's text) changes execution; agents read it as instruction.

Stages a setup rule marks ``never`` are declared ``authorizable: false`` and no
start can authorize them. Setup ``authorize[]`` rules (``auto``) are evaluated by
the package that generates the pipeline workflows (V6).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from cognis.core.feedback.primitives import FeedbackError
from cognis.models.task import WorkAuthorization
from cognis.models.workflow import canonical_workflow_digest

if TYPE_CHECKING:
    from cognis.models.rich_items import WorkPipeline
    from cognis.models.task import TaskModel
    from cognis.models.workflow import StepDefinition, Workflow


def authorize_start(
    pipeline: WorkPipeline | None,
    requested: list[str] | None,
    *,
    by: str,
    text: str | None,
    now: datetime | None = None,
) -> WorkAuthorization:
    """The record of a start; 422 ``stage_not_authorizable`` for any other stage ID.

    ``requested=None`` takes the pipeline's ``authorize_default``; without a
    pipeline nothing can be authorized.
    """

    stages = list(
        dict.fromkeys(
            requested
            if requested is not None
            else (pipeline.authorize_default if pipeline is not None else [])
        )
    )
    allowed = (
        {stage.id for stage in pipeline.stages if stage.authorizable}
        if pipeline is not None
        else set()
    )
    unknown = [stage for stage in stages if stage not in allowed]
    if unknown:
        raise FeedbackError(
            422,
            "stage_not_authorizable",
            "The pipeline does not let a start authorize: " + ", ".join(unknown[:12]),
        )
    return WorkAuthorization(
        stages=stages,
        by=by,
        at=now or datetime.now(UTC),
        pipeline=pipeline.id if pipeline is not None else None,
        text=(text or "").strip()[:4000] or None,
    )


@dataclass(frozen=True, slots=True)
class StagePreauthorization:
    """A step that runs because its stage was authorized at the start."""

    stage: str
    by: str


def bind_to_workflow(record: WorkAuthorization, workflow: Workflow) -> WorkAuthorization:
    """The record bound to the workflow definition the task is submitted with."""

    return record.model_copy(update={"workflow_digest": canonical_workflow_digest(workflow)})


def stage_preauthorization(
    task: TaskModel, step: StepDefinition, workflow: Workflow
) -> StagePreauthorization | None:
    """Whether the task's start authorized the stage this step belongs to.

    ``workflow`` is the definition the task runs (its pinned effective workflow).
    """

    record = task.work_authorization
    if record is None or step.stage is None or step.stage.id not in record.stages:
        return None
    if record.workflow_digest is None or record.workflow_digest != canonical_workflow_digest(
        workflow
    ):
        return None
    return StagePreauthorization(stage=step.stage.id, by=record.by)
