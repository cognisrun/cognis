"""Asking the document's agent to fix a failed action run, through the real feedback path."""

import pytest
from sqlalchemy import select

from cognis.core.document_people import PersonGrantRequest, set_person
from cognis.store import feedback_models as rows
from cognis.store.models import (
    DeliverableActionRun,
    DirectTurnRequestRow,
    InboxNotificationRow,
    Task,
)
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_runtime import actions, endpoint, publish  # noqa: F401

ASK = "Tohle nefunguje, oprav to prosím."


async def _failed_run(h, client, row, user=OWNER) -> str:
    started = await client.post(
        endpoint(row), headers={"x-test-user": user}, json={"idempotency_key": "first"}
    )
    assert started.status_code == 200, started.text
    run = started.json()
    async with h.factory() as db:
        task = await db.get(Task, run["task_id"])
        task.status = "failed"
        record = await db.get(DeliverableActionRun, run["run_id"])
        record.status = "failed"
        record.error = "The stock ledger was locked."
        await db.commit()
    return run["run_id"]


@pytest.mark.asyncio
async def test_owner_sends_a_failed_run_to_the_agent_once_and_sees_its_answer(actions):  # noqa: F811
    h, _, client = actions
    row = await publish(h)
    run_id = await _failed_run(h, client, row)
    fix = f"/api/v1/deliverables/{row.deliverable_id}/action-runs/{run_id}/fix"

    before = await client.get(fix, headers={"x-test-user": OWNER})
    assert before.status_code == 200, before.text
    assert (before.json()["state"], before.json()["can_send"]) == ("none", True)
    assert before.json()["conversation_id"] == h.conversation_id

    sent = await client.post(fix, headers={"x-test-user": OWNER}, json={"body": ASK})
    again = await client.post(fix, headers={"x-test-user": OWNER}, json={"body": ASK})
    assert sent.status_code == again.status_code == 200, sent.text
    assert sent.json()["state"] == "working"
    assert sent.json()["conversation_id"] == h.conversation_id
    assert again.json()["thread_id"] == sent.json()["thread_id"]

    # One message reached the agent's conversation, carrying the comment and the run.
    assert len(h.scheduler.calls) == 1
    async with h.factory() as db:
        threads = (await db.scalars(select(rows.FeedbackThreadRow))).all()
        submissions = (await db.scalars(select(rows.FeedbackSubmissionRow))).all()
        turns = (await db.scalars(select(DirectTurnRequestRow))).all()
    assert len(threads) == 1 and len(submissions) == 1
    assert [turn.conversation_id for turn in turns] == [h.conversation_id]
    message = turns[0].payload["content"]
    assert run_id in message and "“Record stock”" in message
    # The comment sits at the action's block (an unnamed block: its revision-local path).
    thread = await h.service.threads.thread(h.actor, threads[0].thread_id)
    assert thread.anchor.locator.model_dump(exclude_none=True) == {
        "kind": "rich",
        "block_id": "/blocks/0",
        "identity": "revision_local",
        "field_path": [],
    }

    # The agent asks back without resolving: the person sees it waits for them, in the thread,
    # not as an inbox entry.
    await h.service.threads.agent_answer(
        thread_id=threads[0].thread_id,
        agent_id=h.agent_id,
        agent_label="Feedback agent",
        reply="Which ledger should I use?",
        resolve=False,
        creation_key="answer-1",
    )
    waiting = await client.get(fix, headers={"x-test-user": OWNER})
    assert waiting.json()["state"] == "waiting"
    async with h.factory() as db:
        notices = (await db.scalars(select(InboxNotificationRow))).all()
    assert notices == []


@pytest.mark.asyncio
async def test_a_person_other_than_the_owner_only_comments(actions):  # noqa: F811
    h, _, client = actions
    row = await publish(h)
    async with h.factory() as db:
        await set_person(
            db,
            OWNER,
            "deliverable",
            row.deliverable_id,
            PersonGrantRequest(
                principal_email=OTHER,
                expected_version=0,
                allow_actions=True,
                allow_comments=True,
            ),
        )
        await db.commit()
    run_id = await _failed_run(h, client, row, OTHER)
    fix = f"/api/v1/deliverables/{row.deliverable_id}/action-runs/{run_id}/fix"

    sent = await client.post(fix, headers={"x-test-user": OTHER}, json={"body": ASK})
    assert sent.status_code == 200, sent.text
    assert (sent.json()["state"], sent.json()["can_send"]) == ("awaiting_owner", False)
    assert sent.json()["conversation_id"] is None
    assert h.scheduler.calls == []
    async with h.factory() as db:
        assert (await db.scalars(select(rows.FeedbackSubmissionRow))).all() == []
