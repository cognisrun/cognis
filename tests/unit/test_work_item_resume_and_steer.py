"""`POST /work-items/{id}/resume` and a task's `send` (docs/specs/work-board-v2.md §5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from cognis.core.feedback.primitives import FeedbackError
from cognis.core.workflow_waits import watch_pause_payload
from cognis.store.models import StepRun, TaskCommentRow
from cognis.store.queries import create_agent, create_task, create_user
from tests.unit.test_api_stage7 import _auth_headers, _create_test_client

OWNER = "owner@example.com"
OTHER = "other@example.com"


def _definition(step: dict[str, Any]) -> dict[str, Any]:
    return {"workflow_id": "wf", "name": "Work", "steps": [step]}


async def _seed(app: Any) -> dict[str, str]:
    now = datetime.now(UTC)
    async with app.state.session_factory() as db:
        for email in (OWNER, OTHER):
            await create_user(db, email=email, name=email, password_hash="x", role="user")
        await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
        reviewer = await create_agent(db, agent_id="rev-1", owner_email=OWNER, name="R")
        reviewer.agent_type = "secondary"
        record = {
            "key": "await_review",
            "generation": 1,
            "until_text": "PR approved",
            "on_timeout": "fail",
            "opened_at": now.isoformat(),
            "deadline": (now + timedelta(hours=1)).isoformat(),
        }
        watching = await create_task(
            db,
            task_id="task-watch",
            created_by=OWNER,
            agent_id="agent-1",
            title="Watch",
            status="paused",
            workflow_state={
                "current_step_index": 0,
                "effective_workflow_definition": _definition(
                    {
                        "name": "await_review",
                        "type": "wait",
                        "wait": {
                            "key": "await_review",
                            "until_text": "PR approved",
                            "timeout_seconds": 3600,
                        },
                    }
                ),
                "pending_pause_type": "watch",
                "pending_pause_payload": watch_pause_payload(
                    "task-watch", "await_review", "sr-watch", record
                ),
            },
        )
        db.add(
            StepRun(
                step_run_id="sr-watch",
                task_id=watching.task_id,
                step_name="await_review",
                step_type="wait",
                agent_id="agent-1",
                status="paused",
                attempt_number=1,
                runtime_info={"deterministic_step": True, "wait": record},
            )
        )
        ids = {"watch": watching.task_id}
        for name, step, status, pause in (
            (
                "steerable",
                {"name": "work", "type": "run", "allow_questions": True},
                "running",
                None,
            ),
            ("silent", {"name": "work", "type": "run"}, "running", None),
            ("gate", {"name": "work", "type": "run", "allow_questions": True}, "paused", "gate"),
            # A secondary agent's step never takes context comments.
            (
                "secondary",
                {"name": "work", "type": "run", "allow_questions": True, "agent_override": "rev-1"},
                "running",
                None,
            ),
            # Paused on a step question that nobody holds any more.
            (
                "answered",
                {"name": "work", "type": "run", "allow_questions": True},
                "paused",
                "step_input",
            ),
        ):
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id="agent-1",
                title=name,
                status=status,
                workflow_state={
                    "current_step_index": 0,
                    "effective_workflow_definition": _definition(step),
                    "pending_pause_type": pause,
                },
            )
            ids[name] = task.task_id
        await db.commit()
    return ids


def _code(response: Any) -> str:
    # Route errors arrive as `error`, service (FeedbackError) errors as `detail`.
    body = response.json()
    return (body.get("error") or body["detail"])["code"]


def test_owner_resumes_a_watch_once_and_others_cannot(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app
        ids = client.portal.call(_seed, app)
        owner = _auth_headers(app, email=OWNER)
        other = _auth_headers(app, email=OTHER)
        item_id = f"task:{ids['watch']}"

        shown = client.get(f"/api/v1/work-items/{item_id}", headers=owner).json()
        assert shown["state"] == "paused"
        assert {key: shown["waiting"][key] for key in ("kind", "prompt", "key", "generation")} == {
            "kind": "watch",
            "prompt": "PR approved",
            "key": "await_review",
            "generation": 1,
        }
        assert "send" not in shown["actions"]

        body = {
            "key": "await_review",
            "generation": 1,
            "outcome": "met",
            "evidence": [{"label": "PR", "url": "https://git.example.org/pr/1"}],
        }
        assert (
            client.post(
                f"/api/v1/work-items/{item_id}/resume", headers=other, json=body
            ).status_code
            == 404
        )
        stale = client.post(
            f"/api/v1/work-items/{item_id}/resume", headers=owner, json={**body, "generation": 2}
        )
        assert (stale.status_code, _code(stale)) == (409, "stale_wait")
        invalid = client.post(
            f"/api/v1/work-items/{item_id}/resume",
            headers=owner,
            json={
                **body,
                "evidence": [{"label": "Both", "url": "https://example.org", "artifact_id": "a"}],
            },
        )
        assert invalid.status_code == 422

        resumed = client.post(f"/api/v1/work-items/{item_id}/resume", headers=owner, json=body)
        assert resumed.status_code == 200, resumed.text
        assert (resumed.json()["state"], resumed.json()["waiting"]) == ("queued", None)
        repeated = client.post(f"/api/v1/work-items/{item_id}/resume", headers=owner, json=body)
        assert repeated.status_code == 200
        conflicting = client.post(
            f"/api/v1/work-items/{item_id}/resume",
            headers=owner,
            json={**body, "outcome": "failed"},
        )
        assert (conflicting.status_code, _code(conflicting)) == (409, "wait_already_resolved")

        async def resolution() -> dict:
            async with app.state.session_factory() as db:
                run = await db.get(StepRun, "sr-watch")
                return run.runtime_info["wait"]["resolution"]

        recorded = client.portal.call(resolution)
        assert (recorded["outcome"], recorded["resolved_by"], recorded["evidence"]) == (
            "met",
            f"user:{OWNER}",
            [{"label": "PR", "url": "https://git.example.org/pr/1"}],
        )


def test_a_message_reaches_only_a_running_step_that_takes_questions(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app
        ids = client.portal.call(_seed, app)
        owner = _auth_headers(app, email=OWNER)
        other = _auth_headers(app, email=OTHER)

        steerable = f"task:{ids['steerable']}"
        assert (
            "send" in client.get(f"/api/v1/work-items/{steerable}", headers=owner).json()["actions"]
        )
        sent = client.post(
            f"/api/v1/work-items/{steerable}/send",
            headers=owner,
            json={"text": "  Use the v2 API.  "},
        )
        assert sent.status_code == 202, sent.text
        assert (
            client.post(
                f"/api/v1/work-items/{steerable}/send", headers=other, json={"text": "Hi"}
            ).status_code
            == 404
        )

        for name in ("silent", "gate", "watch", "secondary", "answered"):
            refused = client.post(
                f"/api/v1/work-items/task:{ids[name]}/send", headers=owner, json={"text": "Hi"}
            )
            assert (refused.status_code, _code(refused)) == (409, "not_steerable"), name
        for name in ("silent", "gate", "watch"):
            actions = client.get(f"/api/v1/work-items/task:{ids[name]}", headers=owner).json()[
                "actions"
            ]
            assert "send" not in actions, name

        async def comments() -> list[tuple[str, str, str, str | None]]:
            async with app.state.session_factory() as db:
                rows = await db.scalars(select(TaskCommentRow))
                return [(row.task_id, row.body, row.intent, row.target_step) for row in rows]

        assert client.portal.call(comments) == [
            (ids["steerable"], "Use the v2 API.", "context_only", "work")
        ]

        async def foreign_steer() -> None:
            await app.state.managed_work.steer_task(
                user_email=OTHER, task_id=ids["steerable"], text="Stop"
            )

        with pytest.raises(FeedbackError) as forbidden:
            client.portal.call(foreign_steer)
        assert (forbidden.value.status, forbidden.value.code) == (403, "not_owner")
