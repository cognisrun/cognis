"""Undo of document actions and the reader's action history, through HTTP."""

from __future__ import annotations

import pytest

from cognis.store.models import DeliverableActionRun, Task
from tests.unit.test_feedback_runtime import OWNER, Harness, harness  # noqa: F401
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401


def _body():
    item = {"id": {"type": "text", "max_length": 32}}
    run = {"steps": [{"name": "write", "type": "run", "prompt": "Record it."}]}
    return {
        "type": "report",
        "title": "Items",
        "actions": {
            "done": {
                "label": "Done",
                "inputs": item,
                "optimistic": {"hide": True},
                "undo": {"run": "reopen", "item_input": "id"},
                "workflow": run,
            },
            "reopen": {"label": "Reopen", "inputs": item, "workflow": run},
        },
        "blocks": [{"type": "action_history", "title": "Recent"}],
    }


async def _complete(h: Harness, task_id: str, undo: dict | None) -> None:
    async with h.factory() as db:
        task = await db.get(Task, task_id)
        task.status = "completed"
        task.workflow_state = {
            **task.workflow_state,
            "effective_workflow_definition": {"steps": [{"name": "write", "type": "run"}]},
            "step_outputs": {
                "write": {"summary": "Recorded.", "outputs": {"undo": undo} if undo else {}}
            },
        }
        await db.commit()


@pytest.mark.asyncio
async def test_undo_runs_the_declared_inverse_with_result_inputs_once(actions):  # noqa: F811
    h, _, client = actions
    row = await publish(h, body=_body())
    base = f"/api/v1/deliverables/{row.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(action: str, key: str, **body):
        response = await client.post(
            f"{base}/actions/{action}/runs", headers=headers, json={"idempotency_key": key, **body}
        )
        return response

    async def history(**params):
        response = await client.get(
            f"{base}/action-runs", headers=headers, params={"mine": "true", **params}
        )
        assert response.status_code == 200, response.text
        return response.json()

    done = (await run("done", "d1", inputs={"id": "a"}, item_label="Send the budget")).json()
    assert done["item_label"] == "Send the budget"
    queued = (await history(limit=10))["items"][0]
    assert queued["undo"] is None  # not completed yet
    await _complete(h, done["task_id"], {"id": "a"})
    listed = (await history(limit=10))["items"][0]
    assert listed["undo"] == {"run": "reopen", "available": True, "reason": None}

    # The inverse takes what the workflow returned, not what the caller sends.
    undo = await run("reopen", "u1", inputs={"id": "zzz"}, undo_of=done["run_id"])
    assert undo.status_code == 200, undo.text
    assert (undo.json()["undo_of"], undo.json()["item_label"]) == (
        done["run_id"],
        "Send the budget",
    )
    async with h.factory() as db:
        task = await db.get(Task, undo.json()["task_id"])
        assert task.workflow_state["action_context"]["inputs"] == {"id": "a"}

    again = await run("reopen", "u2", undo_of=done["run_id"])
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "undo_unavailable")
    by_id = {item["run_id"]: item for item in (await history(limit=10))["items"]}
    assert by_id[done["run_id"]]["undo"] == {
        "run": "reopen",
        "available": False,
        "reason": "undone",
    }

    # A later change of the same item ends undo; a change of another item does not.
    second = (await run("done", "d2", inputs={"id": "b"})).json()
    await _complete(h, second["task_id"], {"id": "b"})
    other = (await run("done", "d3", inputs={"id": "c"})).json()
    by_id = {item["run_id"]: item for item in (await history(limit=10))["items"]}
    assert by_id[second["run_id"]]["undo"]["available"] is True
    await run("reopen", "manual", inputs={"id": "b"})
    by_id = {item["run_id"]: item for item in (await history(limit=10))["items"]}
    assert by_id[second["run_id"]]["undo"] == {
        "run": "reopen",
        "available": False,
        "reason": "changed",
    }
    refused = await run("reopen", "u3", undo_of=second["run_id"])
    assert refused.status_code == 409

    # A completed run whose workflow returned nothing cannot be undone.
    await _complete(h, other["task_id"], None)
    by_id = {item["run_id"]: item for item in (await history(limit=10))["items"]}
    assert by_id[other["run_id"]]["undo"]["reason"] == "no_result"

    # Pages, newest first.
    first = await history(limit=2)
    assert len(first["items"]) == 2 and first["next_cursor"] == first["items"][-1]["run_id"]
    rest = await history(limit=50, cursor=first["next_cursor"])
    assert rest["next_cursor"] is None
    seen = [item["run_id"] for item in first["items"] + rest["items"]]
    assert len(seen) == len(set(seen)) == 5
    assert seen[-1] == done["run_id"]
    # Filtered to some actions, paging stays within them.
    only = await history(limit=1, action=["done"])
    assert [item["action"] for item in only["items"]] == ["done"] and only["next_cursor"]


@pytest.mark.asyncio
async def test_undo_binds_the_original_run_not_the_current_request(actions):  # noqa: F811
    h, _, client = actions
    body = _body()
    body["params"] = {"list": {"type": "text", "default": "home", "max_length": 20}}
    # A one-click inverse joins identical requests; an undo must still be its own run.
    body["actions"]["reopen"]["confirm_in_view"] = False
    row = await publish(h, body=body)
    base = f"/api/v1/deliverables/{row.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(action: str, key: str, **body):
        return await client.post(
            f"{base}/actions/{action}/runs", headers=headers, json={"idempotency_key": key, **body}
        )

    done = (await run("done", "d1", inputs={"id": "a"}, params={"list": "work"})).json()
    await _complete(h, done["task_id"], {"id": "a"})
    # A direct reopen with the inputs the undo will carry; identical requests join
    # within the debounce window whatever their outcome, but an undo is its own run.
    direct = (await run("reopen", "r1", inputs={"id": "a"}, params={"list": "work"})).json()
    async with h.factory() as db:
        (await db.get(Task, direct["task_id"])).status = "failed"
        (await db.get(DeliverableActionRun, direct["run_id"])).status = "failed"
        await db.commit()

    # The reader has since switched the list; the undo still reopens "a" in "work".
    undo = await run("reopen", "u1", undo_of=done["run_id"], params={"list": "home"})
    assert undo.status_code == 200, undo.text
    assert undo.json()["run_id"] != direct["run_id"]
    assert undo.json()["undo_of"] == done["run_id"]
    async with h.factory() as db:
        context = (await db.get(Task, undo.json()["task_id"])).workflow_state["action_context"]
    assert (context["inputs"], context["params"]) == ({"id": "a"}, {"list": "work"})


@pytest.mark.asyncio
async def test_a_revision_that_changes_the_inverse_ends_undo(actions):  # noqa: F811
    h, _, client = actions
    row = await publish(h, body=_body())
    headers = {"x-test-user": OWNER}
    done = (
        await client.post(
            f"/api/v1/deliverables/{row.deliverable_id}/actions/done/runs",
            headers=headers,
            json={"idempotency_key": "d1", "inputs": {"id": "a"}},
        )
    ).json()
    await _complete(h, done["task_id"], {"id": "a"})

    # Same names and input shape, a different inverse workflow.
    revised = _body()
    revised["actions"]["reopen"]["workflow"]["steps"][0]["prompt"] = "Delete it."
    newest = await publish(h, body=revised, supersedes=row.deliverable_id)
    base = f"/api/v1/deliverables/{newest.deliverable_id}"
    listed = await client.get(
        f"{base}/action-runs", headers=headers, params={"mine": "true", "limit": 10}
    )
    assert listed.json()["items"][0]["undo"] == {
        "run": "reopen",
        "available": False,
        "reason": "revised",
    }
    refused = await client.post(
        f"{base}/actions/reopen/runs",
        headers=headers,
        json={"idempotency_key": "u1", "undo_of": done["run_id"]},
    )
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "undo_unavailable")


@pytest.mark.asyncio
async def test_a_revision_that_repoints_data_ends_undo(actions):  # noqa: F811
    h, _, client = actions
    body = _body()
    first, second = [
        (await h.source(data, "application/json", "tasks.json")).source.content_ref
        for data in (b'{"rows":[]}', b'{"rows":[1]}')
    ]
    body["data_sources"] = {"tasks": {"artifact": first}}
    row = await publish(h, body=body)
    headers = {"x-test-user": OWNER}
    done = (
        await client.post(
            f"/api/v1/deliverables/{row.deliverable_id}/actions/done/runs",
            headers=headers,
            json={"idempotency_key": "d1", "inputs": {"id": "a"}},
        )
    ).json()
    await _complete(h, done["task_id"], {"id": "a"})

    # Identical actions; the alias now names other data.
    body["data_sources"] = {"tasks": {"artifact": second}}
    newest = await publish(h, body=body, supersedes=row.deliverable_id)
    base = f"/api/v1/deliverables/{newest.deliverable_id}"
    listed = await client.get(
        f"{base}/action-runs", headers=headers, params={"mine": "true", "limit": 10}
    )
    assert listed.json()["items"][0]["undo"]["reason"] == "revised"
    refused = await client.post(
        f"{base}/actions/reopen/runs",
        headers=headers,
        json={"idempotency_key": "u1", "undo_of": done["run_id"]},
    )
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "undo_unavailable")


@pytest.mark.asyncio
async def test_an_undo_cannot_reuse_a_direct_runs_key(actions):  # noqa: F811
    h, _, client = actions
    row = await publish(h, body=_body())
    base = f"/api/v1/deliverables/{row.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(action: str, key: str, **body):
        return await client.post(
            f"{base}/actions/{action}/runs", headers=headers, json={"idempotency_key": key, **body}
        )

    done = (await run("done", "d1", inputs={"id": "a"})).json()
    await _complete(h, done["task_id"], {"id": "a"})
    direct = await run("reopen", "k1", inputs={"id": "a"})
    assert direct.status_code == 200, direct.text

    reused = await run("reopen", "k1", undo_of=done["run_id"])
    assert (reused.status_code, reused.json()["detail"]["code"]) == (409, "idempotency_conflict")
    async with h.factory() as db:  # the direct run failed, so the item is unchanged
        (await db.get(Task, direct.json()["task_id"])).status = "failed"
        (await db.get(DeliverableActionRun, direct.json()["run_id"])).status = "failed"
        await db.commit()
    # The same key for the same undo is a retry and returns that undo.
    first = await run("reopen", "u1", undo_of=done["run_id"])
    retried = await run("reopen", "u1", undo_of=done["run_id"])
    assert first.status_code == retried.status_code == 200
    assert retried.json()["run_id"] == first.json()["run_id"]
