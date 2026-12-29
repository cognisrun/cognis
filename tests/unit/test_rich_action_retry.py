"""Trying a failed action run again with what the person entered, through HTTP and the engine."""

import asyncio

import pytest
from sqlalchemy import func, select

from cognis.core.action_outcomes import action_open_href
from cognis.core.document_people import PersonGrantRequest, set_person
from cognis.core.task_queue import _row_to_task_model
from cognis.core.work_items import _project_rows
from cognis.models.task import TaskStatus
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableActionRun,
    RecordingRow,
    StepRun,
    Task,
)
from cognis.store.queries import update_task_status
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401
from tests.unit.test_rich_action_files import upload, upload_url
from tests.unit.test_rich_action_intake import intake_document, recording
from tests.unit.test_rich_action_intake import run as submit_intake
from tests.unit.test_rich_actions_runtime import actions, endpoint, publish  # noqa: F401
from tests.unit.test_workflow_deterministic_execution import _engine_runtime

HEADERS = {"x-test-user": OWNER}
ENTERED = {"grams": 18, "note": "Flat white"}


def _body(label="Log coffee", *, note_max=80):
    return {
        "type": "report",
        "title": "Coffee log",
        "actions": {
            "record": {
                "label": label,
                "inputs": {
                    "grams": {"type": "number", "min": 1, "max": 1000},
                    "note": {"type": "text", "max_length": note_max, "default": ""},
                    "photo": {
                        "type": "file",
                        "accept": ["image/*"],
                        "max_bytes": 1_000_000,
                        "max_files": 2,
                    },
                },
                "workflow": {
                    "steps": [
                        {
                            "name": "receive",
                            "type": "complete",
                            "complete": {
                                "summary": "Logged",
                                "outputs": {
                                    "grams": "{{ inputs.grams }}",
                                    "photo": "{{ inputs.photo[0].artifact_id }}",
                                },
                            },
                        }
                    ]
                },
            }
        },
        "blocks": [{"type": "action", "title": label, "run": "record"}],
    }


READ_STEP = {"tool_read_only": True, "allow_side_effects": False, "dispatch_started": True}
WRITE_STEP = {"tool_read_only": False, "allow_side_effects": True, "dispatch_started": True}


async def _failed_with_photo(h, client, document, step=READ_STEP):
    """A run with values and a photo whose task failed on one recorded tool step."""
    sent = await upload(client, upload_url(document), HEADERS, "first")
    assert sent.status_code == 200, sent.text
    photo = sent.json()
    started = await client.post(
        endpoint(document),
        headers=HEADERS,
        json={"idempotency_key": "first", "inputs": {**ENTERED, "photo": [photo["artifact_id"]]}},
    )
    assert started.status_code == 200, started.text
    run = started.json()
    async with h.factory() as db:
        task = await db.get(Task, run["task_id"])
        task.status = "failed"
        db.add(
            StepRun(
                step_run_id=f"sr_{run['run_id']}",
                task_id=task.task_id,
                step_name="receive",
                step_type="tool_call",
                agent_id=h.agent_id,
                attempt_number=task.attempt_number,
                status="failed",
                runtime_info=step,
            )
        )
        await db.commit()
    return run, photo


def _again(run, **extra):
    return {"idempotency_key": "tap", "retry_of": run["run_id"], **extra}


async def _read(client, document, run_id):
    found = await client.get(
        f"/api/v1/deliverables/{document.deliverable_id}/action-runs/{run_id}", headers=HEADERS
    )
    assert found.status_code == 200, found.text
    return found.json()


@pytest.mark.asyncio
async def test_try_again_completes_with_the_same_values_and_file(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    document = await publish(h, body=_body())
    run, photo = await _failed_with_photo(h, client, document)
    # Needs you names the run it offers to try again, to its owner.
    async with h.factory() as db:
        failed_task = await db.get(Task, run["task_id"])
        [item] = await _project_rows(db, OWNER, [failed_task])
        assert item.action_run.model_dump() == {
            "document_id": document.lineage_id,
            "action": "record",
            "run_id": run["run_id"],
        }
        [seen] = await _project_rows(db, OTHER, [failed_task])
        assert seen.action_run is None
        # So does the notification's link.
        record = await db.get(DeliverableActionRun, run["run_id"])
        assert action_open_href(None, record) == (
            f"/d/{document.lineage_id}?action=record&run={run['run_id']}"
        )
    before = await _read(client, document, run["run_id"])
    assert (before["can_retry"], before["retried_by"]) == (True, None)

    # Two quick taps: one new run.
    taps = await asyncio.gather(
        *[client.post(endpoint(document), headers=HEADERS, json=_again(run)) for _ in range(2)]
    )
    assert [tap.status_code for tap in taps] == [200, 200], [tap.text for tap in taps]
    again = taps[0].json()
    assert taps[1].json()["run_id"] == again["run_id"] != run["run_id"]
    assert again["inputs"] == {**ENTERED, "photo": [photo]}
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(DeliverableActionRun)) == 2
        uploads = select(func.count()).where(ArtifactRecordRow.purpose == "action_input")
        assert await db.scalar(uploads) == 1
        task = _row_to_task_model(await db.get(Task, again["task_id"]))
        assert await update_task_status(db, task.task_id, "running")
        await db.commit()

    # The workflow really gets the values and the photo.
    _, _, engine, _, _ = await _engine_runtime(tmp_path, database_engine=h.engine)
    task.status = TaskStatus.RUNNING
    workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
    result = await engine.execute_workflow(task, workflow)
    assert result.status == TaskStatus.COMPLETED, result.workflow_state
    assert result.workflow_state.step_outputs["receive"]["outputs"] == {
        "grams": 18,
        "photo": photo["artifact_id"],
    }

    # The failed run knows what replaced it, and starts no other one.
    after = await _read(client, document, run["run_id"])
    assert (after["can_retry"], after["retried_by"]) == (False, again["run_id"])
    listed = await client.get(
        f"/api/v1/deliverables/{document.deliverable_id}/action-runs", headers=HEADERS
    )
    assert {item["run_id"]: item["retried_by"] for item in listed.json()["items"]} == {
        run["run_id"]: again["run_id"],
        again["run_id"]: None,
    }
    third = await client.post(endpoint(document), headers=HEADERS, json=_again(run))
    assert third.json()["run_id"] == again["run_id"]


@pytest.mark.asyncio
async def test_a_possible_write_is_repeated_only_when_the_person_says_so(actions):  # noqa: F811
    h, _, client = actions
    document = await publish(h, body=_body())
    run, photo = await _failed_with_photo(h, client, document, WRITE_STEP)

    asked = await client.post(endpoint(document), headers=HEADERS, json=_again(run))
    assert asked.status_code == 409
    assert "repeat_unconfirmed" in asked.text
    # Nor through a form that was filled in again.
    changed = _again(run, inputs={**ENTERED, "photo": [photo["artifact_id"]]})
    asked = await client.post(endpoint(document), headers=HEADERS, json=changed)
    assert asked.status_code == 409
    assert "repeat_unconfirmed" in asked.text
    async with h.factory() as db:
        assert await db.scalar(select(func.count()).select_from(DeliverableActionRun)) == 1

    confirmed = await client.post(
        endpoint(document), headers=HEADERS, json=_again(run, confirm_repeat=True)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["inputs"]["photo"] == [photo]


@pytest.mark.asyncio
async def test_the_same_data_runs_on_a_document_that_changed_since(actions):  # noqa: F811
    h, _, client = actions
    document = await publish(h, body=_body())
    # The write met a newer revision, so it saved nothing.
    conflict = {**WRITE_STEP, "revision_conflict_head": "dlv_" + "a" * 32}
    run, photo = await _failed_with_photo(h, client, document, conflict)
    current = await publish(h, body=_body("Log a coffee"), supersedes=document.deliverable_id)

    again = await client.post(endpoint(document), headers=HEADERS, json=_again(run))
    assert again.status_code == 200, again.text
    assert again.json()["deliverable_id"] == current.deliverable_id
    assert again.json()["inputs"] == {**ENTERED, "photo": [photo]}


@pytest.mark.asyncio
async def test_changed_values_keep_the_photo_that_was_sent(actions):  # noqa: F811
    h, _, client = actions
    document = await publish(h, body=_body())
    run, photo = await _failed_with_photo(h, client, document)
    # The form takes only a shorter note now, so the same data cannot run; the photo stays.
    current = await publish(h, body=_body(note_max=5), supersedes=document.deliverable_id)
    refused = await client.post(endpoint(current), headers=HEADERS, json=_again(run))
    assert refused.status_code == 422
    assert "invalid_inputs" in refused.text

    entered = {"grams": 20, "note": "Milk"}
    changed = await client.post(
        endpoint(current),
        headers=HEADERS,
        json=_again(run, inputs={**entered, "photo": [photo["artifact_id"]]}),
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["inputs"] == {**entered, "photo": [photo]}


@pytest.mark.asyncio
async def test_an_attempt_that_took_the_photo_keeps_it(actions):  # noqa: F811
    h, _, client = actions
    document = await publish(h, body=_body())
    run, photo = await _failed_with_photo(h, client, document)
    changed = await client.post(
        endpoint(document),
        headers=HEADERS,
        json=_again(run, inputs={**ENTERED, "grams": 20, "photo": [photo["artifact_id"]]}),
    )
    assert changed.status_code == 200, changed.text

    stale = await client.post(endpoint(document), headers=HEADERS, json=_again(run))
    assert stale.status_code == 409
    async with h.factory() as db:
        artifact = await db.get(ArtifactRecordRow, photo["artifact_id"])
        assert artifact.source_anchor.startswith(changed.json()["run_id"] + ":")


@pytest.mark.asyncio
async def test_only_the_person_who_ran_it_may_try_again(actions):  # noqa: F811
    h, _, client = actions
    document = await publish(h, body=_body())
    run, photo = await _failed_with_photo(h, client, document)
    other = {"x-test-user": OTHER}
    # Neither without access nor as a colleague who may run the action themselves, and not by
    # naming the photo with values of their own.
    own_values = _again(run, inputs={**ENTERED, "photo": [photo["artifact_id"]]})
    for granted in (False, True):
        if granted:
            async with h.factory() as db:
                await set_person(
                    db,
                    OWNER,
                    "deliverable",
                    document.deliverable_id,
                    PersonGrantRequest(
                        principal_email=OTHER, expected_version=0, allow_actions=True
                    ),
                )
                await db.commit()
        for body in (_again(run), own_values):
            refused = await client.post(endpoint(document), headers=other, json=body)
            assert refused.status_code == 404, refused.text

    # A run that did not fail has nothing to try again.
    async with h.factory() as db:
        (await db.get(Task, run["task_id"])).status = "completed"
        await db.commit()
    done = await client.post(endpoint(document), headers=HEADERS, json=_again(run))
    assert done.status_code == 409


@pytest.mark.asyncio
async def test_a_transcript_needs_access_to_its_recording_at_each_attempt(actions):  # noqa: F811
    h, _, client = actions
    document = await intake_document(h)
    call = await recording(h, OWNER, transcript=True)
    first = await submit_intake(client, document, "first", {"text": "Call", "recordings": [call]})
    transcript = first.json()["inputs"]["intake"]["recordings"][0]["transcript"]
    async with h.factory() as db:
        (await db.get(Task, first.json()["task_id"])).status = "failed"
        await db.commit()

    # Not as an ordinary file of the failed run.
    as_file = {"intake": {"text": "Call", "files": [transcript["artifact_id"]]}}
    smuggled = await client.post(
        endpoint(document), headers=HEADERS, json=_again(first.json(), inputs=as_file)
    )
    assert smuggled.status_code == 403, smuggled.text

    again = await client.post(endpoint(document), headers=HEADERS, json=_again(first.json()))
    assert again.status_code == 200, again.text
    async with h.factory() as db:
        (await db.get(Task, again.json()["task_id"])).status = "failed"
        (await db.get(RecordingRow, call)).owner_email = OTHER
        (await db.get(ArtifactRecordRow, call)).owner_email = OTHER
        await db.commit()
    revoked = await client.post(endpoint(document), headers=HEADERS, json=_again(again.json()))
    assert revoked.status_code == 403, revoked.text
