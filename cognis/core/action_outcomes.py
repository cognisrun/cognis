"""How a document action run that did not succeed is told apart and worded.

A refusal is the document's own check rejecting the action (an ``error()`` or guard
rejection of its ``data_sql`` step): an expected answer the document author wrote, shown
at the button. Every other unsuccessful run is a failure. The cause is read from the failed
step run (``refusal_from_step_runs``); the engine derives it once, at the terminal outcome,
into the task's ``result_data`` so the notification and work-item decisions need no step
runs, and the action run reports the same fact as ``error_source``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from cognis.models.task import WorkOrigin
    from cognis.models.workflow import WorkflowState
    from cognis.store.models import DeliverableActionRun, StepRun

#: ``Task.result_data`` key holding the author's refusal message.
ACTION_REFUSAL_KEY = "refusal"

DOCUMENT_ACTION_SOURCE = "deliverable_action"


def refusal_from_step_runs(
    state: WorkflowState, step_runs: Sequence[StepRun], attempt_number: int
) -> str | None:
    """The author's message when the step the run failed on was refused by the document itself.

    The cause is the failed step run's recorded ``sql_user_error`` (a ``data_sql`` ``error()`` or
    guard rejection): the same fact the action run reports as ``error_source="document"``.
    """

    definitions = (state.effective_workflow_definition or {}).get("steps", [])
    if not 0 <= state.current_step_index < len(definitions):
        return None
    failed_name = definitions[state.current_step_index]["name"]
    failed = next(
        (
            step
            for step in reversed(step_runs)
            if step.step_name == failed_name and step.attempt_number == attempt_number
        ),
        None,
    )
    if failed is None or failed.status != "failed":
        return None
    message = (failed.runtime_info or {}).get("sql_user_error")
    return message if isinstance(message, str) and message.strip() else None


def action_open_href(
    origin: WorkOrigin | None, run: DeliverableActionRun | None = None
) -> str | None:
    """The document (or app) an action run came from, scrolled to its button.

    With its ``run`` the address names the run's own document (an app can have several) and
    the run, whose detail opens. The anchor is ``action:<name>[:<row key>]``; the page scrolls
    to the action by name.
    """

    if run is not None:
        return f"/d/{quote(run.lineage_id)}?action={quote(run.action)}&run={quote(run.run_id)}"

    if origin is None or not origin.id or not origin.anchor:
        return None
    parts = origin.anchor.split(":", 2)
    if len(parts) < 2 or parts[0] != "action" or not parts[1]:
        return None
    base = f"/apps/{quote(origin.id)}" if origin.type == "app" else f"/d/{quote(origin.id)}"
    return f"{base}?action={quote(parts[1])}"


def is_action_href(href: str) -> bool:
    """Whether a notification opens a document's button (``action_open_href``)."""

    return href.startswith(("/apps/", "/d/")) and "?action=" in href


#: What a failed action's notification says beyond the action and its document. The run's error can
#: carry validation text or input values, so the cause stays in the detail the notification opens.
ACTION_FAILURE_HINT = "Tap to see what happened and try again."


def action_failure_title(label: str) -> str:
    """The one wording of a failed document action, in document terms."""

    return f"{label} didn't go through"
