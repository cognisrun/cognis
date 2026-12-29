"""Stage projection (docs/specs/work-board-v2.md §7): definition + step runs, no table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cognis.core.work_items import task_work_item
from cognis.core.work_stages import project_stages
from cognis.store.models import StepRun, Task

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _task(steps: list[dict], *, status: str = "running", index: int = 0) -> Task:
    return Task(
        task_id="t1",
        title="Fix",
        agent_id="agent-1",
        created_by="owner@example.com",
        status=status,
        updated_at=T0,
        workflow_state={
            "current_step_index": index,
            "effective_workflow_definition": {"workflow_id": "wf", "steps": steps},
        },
    )


def _run(name: str, status: str, minute: int, *, attempt: int = 1, **values) -> StepRun:
    return StepRun(
        step_run_id=f"sr-{name}-{minute}",
        task_id="t1",
        step_name=name,
        step_type="run",
        agent_id="agent-1",
        status=status,
        attempt=attempt,
        attempt_number=1,
        started_at=T0 + timedelta(minutes=minute),
        completed_at=T0 + timedelta(minutes=minute + 1),
        **values,
    )


STEPS = [
    {
        "name": "implement",
        "type": "run",
        "stage": {"id": "build", "label": "Build", "kind": "agent"},
    },
    {
        "name": "ask",
        "type": "run",
        "agent_override": "agent-2",
        "stage": {"id": "ask_review", "label": "Ask for review", "kind": "communication"},
    },
    {
        "name": "ask_gate",
        "type": "gate",
        "stage": {"id": "ask_review", "label": "Ask for review", "kind": "communication"},
    },
    {"name": "plain", "type": "run"},
    {
        "name": "await_review",
        "type": "wait",
        "stage": {"id": "await_review", "label": "Review", "kind": "watch"},
    },
    {
        "name": "merge",
        "type": "run",
        "stage": {"id": "merge", "label": "Merge", "kind": "action", "owner_hint": "person"},
    },
]


def test_states_follow_the_latest_run_of_the_latest_member_step() -> None:
    runs = [
        _run("implement", "failed", 0),
        _run("implement", "approved", 5, attempt=2),
        # A superseded revision never counts.
        _run("implement", "superseded", 9, attempt=3),
        _run("ask", "approved", 10),
        _run("ask_gate", "paused", 12),
        _run("await_review", "pending", 13),
    ]
    stages = project_stages(_task(STEPS, index=2), runs, include_evidence=True)
    assert [(stage.id, stage.state) for stage in stages] == [
        ("build", "done"),
        ("ask_review", "waiting"),
        ("await_review", "pending"),
        ("merge", "pending"),
    ]
    build, ask, _watch, merge = stages
    # Only the latest generation counts, for its times too.
    assert (build.started_at, build.finished_at) == (
        T0 + timedelta(minutes=5),
        T0 + timedelta(minutes=6),
    )
    assert (ask.started_at, ask.finished_at) == (T0 + timedelta(minutes=10), None)
    assert (ask.owner.kind, ask.owner.id) == ("agent", "agent-2")
    assert (stages[2].owner.kind, merge.owner.kind) == ("other", "person")


def test_every_run_status_maps_to_one_stage_state() -> None:
    expected = {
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
    steps = [STEPS[0]]
    for status, state in expected.items():
        (stage,) = project_stages(
            _task(steps), [_run("implement", status, 0)], include_evidence=False
        )
        assert stage.state == state, status
    (only_superseded,) = project_stages(
        _task(steps), [_run("implement", "superseded", 0)], include_evidence=False
    )
    assert only_superseded.state == "pending"


def test_evidence_is_the_owners_and_only_valid_links_or_artifacts() -> None:
    output = {
        "summary": "met",
        "outputs": {
            "evidence": [
                {"label": "PR #12", "url": "https://git.example.org/pr/12"},
                {"label": "Log", "artifact_id": "art_1"},
                {"label": "Script", "url": "javascript:alert(1)"},
                {"url": "https://example.org/unlabelled"},
            ]
        },
    }
    runs = [_run("await_review", "approved", 0, output=output)]
    steps = [STEPS[4]]
    (owner_view,) = project_stages(_task(steps), runs, include_evidence=True)
    assert [(item.label, item.url, item.artifact_id) for item in owner_view.evidence] == [
        ("PR #12", "https://git.example.org/pr/12", None),
        ("Log", None, "art_1"),
    ]
    (reader_view,) = project_stages(_task(steps), runs, include_evidence=False)
    assert reader_view.evidence == []


def test_a_workflow_without_stage_metadata_has_no_stages() -> None:
    task = _task([{"name": "plain", "type": "run"}])
    assert project_stages(task, [_run("plain", "running", 0)], include_evidence=True) == []
    assert task_work_item(task, controllable=True).stages == []
