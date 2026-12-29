"""Board work results run the board's on_finish action once, as the document owner."""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import duckdb
import pytest
from sqlalchemy import delete, select, update

from cognis.core.events import Event, EventType
from cognis.core.invariants.work_finish import WorkFinishReconciler
from cognis.core.rich_actions import RichActions
from cognis.core.rich_work import RichWork, work_lists
from cognis.core.task_queue import _row_to_task_model
from cognis.core.work_finish_hooks import WorkFinishHooks
from cognis.models.task import TaskStatus
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.direct_turns import DirectTurnPayloadV1, DirectTurnStatus
from cognis.store.models import (
    DeliverableActionRun,
    DirectTurnRequestRow,
    InboxNotificationRow,
    ManagedConversationLink,
    Task,
)
from cognis.store.queries import (
    create_workflow,
    get_artifact_lineage_head,
    get_deliverable_lineage_head,
    settle_managed_conversation_link,
)
from tests.unit.test_artifact_copy import _builtin_engine
from tests.unit.test_board_conversations import OWNER as BOARD_OWNER
from tests.unit.test_board_conversations import board  # noqa: F401
from tests.unit.test_document_chat import chat  # noqa: F401
from tests.unit.test_document_chat import publish as publish_chat
from tests.unit.test_feedback_runtime import OWNER, harness  # noqa: F401
from tests.unit.test_package_work_board_actions import board as board_payload
from tests.unit.test_package_work_board_actions import ledger_file
from tests.unit.test_rich_actions_execution import _start
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401

HEADERS = {"x-test-user": OWNER}


def with_fix_verb(body: dict[str, Any], agent_id: str) -> dict[str, Any]:
    """The packaged board with a task verb on its Board page, as a setup with workflows has."""
    body = copy.deepcopy(body)
    [work] = [b["item"]["work"] for b in work_lists(body).values() if b["id"] == "board"]
    work["agents"] = [agent_id]
    # In place of the last verb: the board already offers as many as a list may.
    work["verbs"][-1] = {"id": "fix", "label": "Fix", "mode": "task", "workflow": "wf_fix"}
    return body


async def finish_runs(factory: Any) -> list[DeliverableActionRun]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(DeliverableActionRun)
                .where(DeliverableActionRun.action == "record_work")
                .order_by(DeliverableActionRun.created_at)
            )
        )


async def ledger_rows(h: Any, ledger: str, sql: str) -> list[tuple[Any, ...]]:
    async with h.factory() as db:
        head = await get_artifact_lineage_head(db, ledger)
    data, _ = await h.store.async_load(head.namespace, head.object_id, head.filename)
    path = Path(f"/tmp/ledger-{uuid4().hex}.duckdb")
    path.write_bytes(data)
    try:
        with duckdb.connect(str(path), read_only=True) as db:
            return db.execute(sql).fetchall()
    finally:
        path.unlink()


@pytest.mark.asyncio
async def test_a_finished_board_task_records_one_run_in_the_ledger(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    async with h.factory() as db:
        await create_workflow(
            db,
            workflow_id="wf_fix",
            name="Fix",
            owner_email=OWNER,
            definition={
                "workflow_id": "wf_fix",
                "name": "Fix",
                "steps": [{"name": "fix", "type": "run", "prompt": "{{ vars.brief }}"}],
            },
        )
        await db.commit()
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    ledger = source.source.content_ref
    document = await publish(h, body=with_fix_verb(board_payload(ledger), h.agent_id))
    hooks = WorkFinishHooks(actions=service)

    async def start(key: str) -> str:
        started = await client.post(
            f"/api/v1/deliverables/{document.lineage_id}/work",
            headers=HEADERS,
            json={
                "block_id": "board",
                "key": key,
                "verb": "fix",
                "idempotency_key": key,
                "params": {"board_view": "all"},
            },
        )
        assert started.status_code == 201, started.text
        return started.json()["work_item"]["id"].removeprefix("task:")

    fixed, failed = await start("tracker:a#1"), await start("mail:m1")
    # Running work has no result yet.
    assert await hooks.finish() == 0
    finished_at = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    async with h.factory() as db:
        for task_id, status, summary, data in (
            (fixed, "completed", "Fixed in #90", {"final_deliverable_id": "dlv_result"}),
            (failed, "failed", None, {"failure_reason": "No access to the mailbox"}),
        ):
            task = await db.get(Task, task_id)
            task.status, task.result_summary, task.completed_at = status, summary, finished_at
            task.result_data = {**(task.result_data or {}), **data}
        await db.commit()

    # No live trigger ran (the event was dropped): the reconciler submits both,
    # and its next pass and the live hooks find the same runs.
    reconciler = WorkFinishReconciler(WorkFinishHooks(actions=service))
    assert await reconciler.reconcile() == 2
    assert await reconciler.reconcile() == 0
    assert await hooks.finish() == 0
    runs = {run.inputs["key"]: run for run in await finish_runs(h.factory)}
    assert set(runs) == {"tracker:a#1", "mail:m1"}
    done = runs["tracker:a#1"]
    assert (done.triggered_by, done.lineage_id, done.deliverable_id) == (
        f"user:{OWNER}",
        document.lineage_id,
        document.deliverable_id,
    )
    assert done.inputs == {
        "work_id": f"task:{fixed}",
        "kind": "task",
        "key": "tracker:a#1",
        "verb": "fix",
        "agent_id": h.agent_id,
        "state": "done",
        "result_summary": "Fixed in #90",
        "deliverable_id": "dlv_result",
        "finished_at": "2026-12-23T10:00:00+00:00",
        "work_title": "Fix: Fix the export",
    }
    assert (runs["mail:m1"].inputs["state"], runs["mail:m1"].inputs["result_summary"]) == (
        "failed",
        "No access to the mailbox",
    )

    # The recorded run executes as the board's own action and fills the ledger.
    engine = await _builtin_engine(h, tmp_path)
    for run in runs.values():
        async with h.factory() as db:
            task = _row_to_task_model(await db.get(Task, run.task_id))
        task = await _start(h, task)
        workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
        executed = await engine.execute_workflow(task, workflow)
        assert executed.status == TaskStatus.COMPLETED, executed.workflow_state.step_outputs
    assert sorted(
        await ledger_rows(
            h, ledger, "SELECT work_id, key, verb, final_state, result_md, result_ref FROM runs"
        )
    ) == sorted(
        [
            (f"task:{fixed}", "tracker:a#1", "fix", "done", "Fixed in #90", "dlv_result"),
            (f"task:{failed}", "mail:m1", "fix", "failed", "No access to the mailbox", None),
        ]
    )
    assert await ledger_rows(h, ledger, "SELECT count(*) FROM log WHERE kind = 'run'") == [(2,)]

    # Nobody else can record a result: the action runs only from the finish hook.
    forged = await client.post(
        f"/api/v1/deliverables/{document.deliverable_id}/actions/record_work/runs",
        headers=HEADERS,
        json={"idempotency_key": "forged", "inputs": dict(done.inputs)},
    )
    assert forged.status_code == 403, forged.text

    # A retry of the failed task reuses its ID; its next result is recorded too.
    async with h.factory() as db:
        task = await db.get(Task, failed)
        task.attempt_number += 1
        task.status, task.result_summary = "completed", "Read it after all"
        await db.commit()
    assert await hooks.finish() == 1
    assert sorted(
        run.inputs["state"]
        for run in await finish_runs(h.factory)
        if run.inputs["work_id"] == f"task:{failed}"
    ) == ["done", "failed"]


@pytest.mark.asyncio
async def test_a_board_without_on_finish_records_nothing(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    client._transport.app.state.rich_work = RichWork(actions=service)
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    body = board_payload(source.source.content_ref, h.agent_id)
    for block in body["pages"][0]["blocks"]:
        (block.get("item") or {}).get("work", {}).pop("on_finish", None)
    document = await publish(h, body=body)
    async with h.factory() as db:
        task = Task(
            task_id=uuid4().hex,
            title="Work on it",
            agent_id=h.agent_id,
            created_by=OWNER,
            status="completed",
            source_type="deliverable_work",
            source_ref=document.lineage_id,
            origin_type="document",
            origin_id=document.lineage_id,
            origin_anchor="work:work_on:tracker:a#1",
        )
        db.add(task)
        await db.commit()

    assert await WorkFinishHooks(actions=service).finish() == 0
    assert await finish_runs(h.factory) == []


async def _on_finish_revision(
    board: Any,  # noqa: F811
    *,
    chat: bool = True,  # noqa: F811
    unrecorded_list: bool = False,
) -> str:
    """Revise the board fixture's document so its list records results.

    ``chat=False`` drops the chat declaration, as every package document has none;
    ``unrecorded_list`` adds a second list with the same verb and no ``on_finish``.
    """
    async with board.h.factory() as db:
        head = await get_deliverable_lineage_head(db, board.lineage_id)
    await hydrate_deliverable_payload(head, board.h.store)
    body = copy.deepcopy(head.rich_payload)
    if not chat:
        body.pop("chat")
    if unrecorded_list:
        other = copy.deepcopy(next(b for b in body["blocks"] if b.get("id") == "needs_you"))
        other["id"] = "watch"
        body["blocks"].append(other)
    body["actions"]["record"] = {
        "label": "Record",
        "inputs": {
            name: {"type": "text", "max_length": 200}
            for name in ("work_id", "kind", "key", "verb", "state", "result_summary")
        },
        "workflow": {"steps": [{"name": "record", "type": "run", "prompt": "Record."}]},
    }
    for block in body["blocks"]:
        if block.get("id") == "needs_you":
            block["item"]["work"]["on_finish"] = "record"
    revised = await publish_chat(
        board.h, body, supersedes=head.deliverable_id, project_id=board.project_id
    )
    return revised.deliverable_id


async def _settle(board: Any, item_id: str, *, error: str | None = None) -> str:  # noqa: F811
    """End the conversation's current turn the way the scheduler settles it."""
    link = await board.link(item_id)
    turn_id = link.active_turn_id
    assert turn_id
    async with board.h.factory() as db:
        await db.execute(
            update(DirectTurnRequestRow)
            .where(DirectTurnRequestRow.turn_id == turn_id)
            .values(
                status=(DirectTurnStatus.FAILED if error else DirectTurnStatus.COMPLETED).value,
                terminal_at=datetime.now(UTC),
            )
        )
        assert await settle_managed_conversation_link(
            db,
            link.link_id,
            expected_active_turn_id=turn_id,
            conversation_state="open",
            turn_state="failed" if error else "completed",
            target_session_id=link.target_session_id or "session",
            last_result_summary=None if error else "Build is green again",
            last_error=error,
            clear_active_turn_id=True,
            clear_notify_on_completion=False,
            completed=True,
        )
        await db.commit()
    return turn_id


@pytest.mark.asyncio
async def test_each_conversation_turn_and_the_close_record_once(board) -> None:  # noqa: F811
    await _on_finish_revision(board)
    hooks = WorkFinishHooks(actions=board.work._document_chat.actions)
    item = await board.start()
    assert await hooks.finish() == 0

    first = await _settle(board, item.id)
    assert await hooks.finish() == 1
    await board.work.send(user_email=BOARD_OWNER, item_id=item.id, text="Also check the docs")
    second = await _settle(board, item.id, error="Model unavailable")
    async with board.h.factory() as db:
        await db.execute(
            update(ManagedConversationLink)
            .where(ManagedConversationLink.link_id == item.id.removeprefix("conv:"))
            .values(conversation_state="closed", closed_at=datetime.now(UTC))
        )
        await db.commit()
    assert await hooks.finish() == 2
    assert await hooks.finish() == 0

    async with board.h.factory() as db:
        recorded = list(
            await db.scalars(
                select(DeliverableActionRun).where(DeliverableActionRun.action == "record")
            )
        )
    # Two turns keyed by turn, and the close; each with the result it had.
    assert first != second
    states = sorted((run.inputs["state"], run.inputs.get("result_summary", "")) for run in recorded)
    assert states == sorted(
        [("done", "Build is green again"), ("failed", "Model unavailable"), ("done", "")]
    )
    assert {run.inputs["work_id"] for run in recorded} == {item.id}
    assert {run.triggered_by for run in recorded} == {f"user:{BOARD_OWNER}"}


@pytest.mark.asyncio
async def test_a_package_board_without_chat_records_its_conversations(board) -> None:  # noqa: F811
    await _on_finish_revision(board, chat=False)
    item = await board.start()
    await _settle(board, item.id)
    assert await WorkFinishHooks(actions=board.work._document_chat.actions).finish() == 1


@pytest.mark.asyncio
async def test_a_verb_two_lists_finish_differently_records_nothing(board) -> None:  # noqa: F811
    await _on_finish_revision(board, unrecorded_list=True)
    item = await board.start()
    await _settle(board, item.id)
    # The anchor does not name the list; the list without on_finish may have started it.
    assert await WorkFinishHooks(actions=board.work._document_chat.actions).finish() == 0


@pytest.mark.asyncio
async def test_a_turn_handed_to_its_continuation_is_not_a_result(board) -> None:  # noqa: F811
    await _on_finish_revision(board)
    hooks = WorkFinishHooks(actions=board.work._document_chat.actions)
    item = await board.start()
    link = await board.link(item.id)
    successor = "turn_" + uuid4().hex
    # The scheduler completes the turn as a handoff and admits its continuation.
    async with board.h.factory() as db:
        await db.execute(
            update(DirectTurnRequestRow)
            .where(DirectTurnRequestRow.turn_id == link.active_turn_id)
            .values(
                status=DirectTurnStatus.COMPLETED.value,
                terminal_at=datetime.now(UTC),
                outcome={"phase": "automatic_continuation_handoff", "successor_turn_id": successor},
            )
        )
        await db.commit()
    await board.turns.store.admit(
        conversation_id=link.target_conversation_id,
        session_id=None,
        agent_id=link.target_agent_id,
        user_id=BOARD_OWNER,
        idempotency_scope=f"test:{link.target_conversation_id}",
        idempotency_key=successor,
        payload=DirectTurnPayloadV1(content="Continue", attachments=[], metadata={}).model_dump(
            mode="json"
        ),
        turn_id=successor,
    )
    async with board.h.factory() as db:
        await db.execute(
            update(ManagedConversationLink)
            .where(ManagedConversationLink.link_id == link.link_id)
            .values(active_turn_id=successor)
        )
        await db.commit()
    assert await hooks.finish() == 0

    assert await _settle(board, item.id) == successor
    assert await hooks.finish() == 1


@pytest.mark.asyncio
async def test_a_settled_turn_is_recorded_as_it_happens(board) -> None:  # noqa: F811
    await _on_finish_revision(board)
    hooks = WorkFinishHooks(actions=board.work._document_chat.actions)
    item = await board.start()
    hooks.start()
    try:
        await _settle(board, item.id)
        recorded: list[DeliverableActionRun] = []
        for _ in range(100):
            async with board.h.factory() as db:
                recorded = list(
                    await db.scalars(
                        select(DeliverableActionRun).where(DeliverableActionRun.action == "record")
                    )
                )
            if recorded:
                break
            await asyncio.sleep(0.1)
    finally:
        await hooks.stop()
    assert [run.inputs["state"] for run in recorded] == ["done"]


@pytest.mark.asyncio
async def test_two_replicas_handling_the_same_result_run_it_once(board) -> None:  # noqa: F811
    await _on_finish_revision(board)
    service: RichActions = board.work._document_chat.actions
    item = await board.start()
    await _settle(board, item.id)
    # Two controllers: each its own hooks over the shared database.
    replica_a, replica_b = WorkFinishHooks(actions=service), WorkFinishHooks(actions=service)
    submitted = await asyncio.gather(
        replica_a.finish(), replica_b.finish(), WorkFinishReconciler(replica_a).reconcile()
    )
    async with board.h.factory() as db:
        recorded = list(
            await db.scalars(
                select(DeliverableActionRun).where(DeliverableActionRun.action == "record")
            )
        )
        tasks = list(
            await db.scalars(select(Task).where(Task.task_id.in_([r.task_id for r in recorded])))
        )
    assert len(recorded) == 1 and len(tasks) == 1
    assert sum(submitted) >= 1


async def _notices(h: Any) -> list[InboxNotificationRow]:
    async with h.factory() as db:
        return list(
            await db.scalars(select(InboxNotificationRow).order_by(InboxNotificationRow.created_at))
        )


async def _list_finished_work(board: Any) -> None:  # noqa: F811
    """Give the board pages, the last one listing finished work that opens by a param."""
    async with board.h.factory() as db:
        head = await get_deliverable_lineage_head(db, board.lineage_id)
    await hydrate_deliverable_payload(head, board.h.store)
    body = copy.deepcopy(head.rich_payload)
    runs = {
        "type": "data_table",
        "layout": "items",
        "id": "runs",
        "row_key": "work_id",
        "columns": [{"key": key, "label": key} for key in ("work_id", "title", "result")],
        "rows": [{"work_id": "conv:x", "title": "Earlier", "result": "Done"}],
        "item": {
            "title_column": "title",
            "run": {"id_column": "work_id", "result_column": "result"},
            "detail": {"param": "open_work"},
        },
    }
    body.setdefault("params", {})["open_work"] = {
        "type": "text",
        "transient": True,
        "default": "",
        "max_length": 200,
    }
    body["pages"] = [
        {"id": "today", "title": "Today", "blocks": body.pop("blocks")},
        {"id": "agents", "title": "Agents", "blocks": [runs]},
    ]
    await publish_chat(board.h, body, supersedes=head.deliverable_id, project_id=board.project_id)


@pytest.mark.asyncio
async def test_the_person_hears_once_when_work_they_started_ends(board) -> None:  # noqa: F811
    await _on_finish_revision(board)
    pushed: list[Event] = []

    async def record(event: Event) -> None:
        pushed.append(event)

    board.bus.subscribe(EventType.INBOX_CREATED, record)
    service: RichActions = board.work._document_chat.actions
    replicas = [WorkFinishHooks(actions=service, event_bus=board.bus) for _ in range(2)]
    item = await board.start()
    assert await replicas[0].finish() == 0
    assert await _notices(board.h) == []

    await _settle(board, item.id)
    await asyncio.gather(*(replica.finish() for replica in replicas))
    await WorkFinishReconciler(replicas[1]).reconcile()
    [notice] = await _notices(board.h)
    assert (notice.user_email, notice.kind) == (BOARD_OWNER, "work.done")
    assert notice.title == "Work on it finished"
    assert notice.body.startswith("Fix the build \u00b7 ")
    # This board lists no finished work: the notice opens the board itself.
    assert notice.href == f"/d/{board.lineage_id}"
    assert [event.data["notification_id"] for event in pushed] == [notice.notification_id]

    await board.work.send(user_email=BOARD_OWNER, item_id=item.id, text="Mind the private plan")
    await _settle(board, item.id, error="Model unavailable")
    await replicas[0].finish()
    failed = (await _notices(board.h))[1]
    assert failed.title == "Work on it failed"
    # Neither the answers nor the messages reach a lock screen.
    shown = " ".join(row.title + row.body for row in await _notices(board.h))
    assert not any(words in shown for words in ("private plan", "green again", "unavailable"))

    # Closing the work is the person's own act.
    async with board.h.factory() as db:
        await db.execute(
            update(ManagedConversationLink)
            .where(ManagedConversationLink.link_id == item.id.removeprefix("conv:"))
            .values(conversation_state="closed", closed_at=datetime.now(UTC))
        )
        await db.commit()
    assert await replicas[0].finish() == 1
    assert len(await _notices(board.h)) == len(pushed) == 2

    # Results recorded before the update that announces them stay silent.
    async with board.h.factory() as db:
        await db.execute(delete(InboxNotificationRow))
        await db.commit()
    await replicas[0].finish()
    assert await _notices(board.h) == []


@pytest.mark.asyncio
async def test_a_notice_opens_the_finished_work_in_the_board(board) -> None:  # noqa: F811
    # Nothing to run at the end of this board's work: the person hears all the same.
    await _list_finished_work(board)
    item = await board.start()
    await _settle(board, item.id)
    hooks = WorkFinishHooks(actions=board.work._document_chat.actions, event_bus=board.bus)
    assert await hooks.finish() == 0
    [notice] = await _notices(board.h)
    target = urlsplit(notice.href)
    assert (target.path, target.fragment) == (f"/d/{board.lineage_id}", "agents")
    assert json.loads(parse_qs(target.query)["params"][0]) == {"open_work": item.id}


@pytest.mark.asyncio
async def test_work_the_chat_started_reports_there_and_tells_the_person(board) -> None:  # noqa: F811
    item = await board.start(started_by="chat")
    assert (await board.link(item.id)).notify_on_completion is True
    await _settle(board, item.id)
    await WorkFinishHooks(actions=board.work._document_chat.actions).finish()
    assert [row.title for row in await _notices(board.h)] == ["Work on it finished"]


@pytest.mark.asyncio
async def test_work_a_workflow_started_is_silent_until_the_person_writes(board) -> None:  # noqa: F811
    hooks = WorkFinishHooks(actions=board.work._document_chat.actions, event_bus=board.bus)
    item = await board.start(started_by="task:sweep")
    await _settle(board, item.id)
    await hooks.finish()
    assert await _notices(board.h) == []

    await board.work.send(user_email=BOARD_OWNER, item_id=item.id, text="Also check the docs")
    await _settle(board, item.id)
    await hooks.finish()
    # Only the answer to the person is news, not what the workflow had before.
    assert [row.title for row in await _notices(board.h)] == ["Work on it finished"]

    # It stays the person's work when their first message is weeks old.
    async with board.h.factory() as db:
        await db.execute(
            update(DirectTurnRequestRow).values(updated_at=datetime.now(UTC) - timedelta(days=20))
        )
        await db.commit()
    await board.work.send(user_email=BOARD_OWNER, item_id=item.id, text="And the changelog")
    await _settle(board, item.id)
    await hooks.finish()
    assert len(await _notices(board.h)) == 2


@pytest.mark.asyncio
async def test_only_recent_board_tasks_of_the_person_are_announced(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    document = await publish(h, body=board_payload(source.source.content_ref, h.agent_id))
    now = datetime.now(UTC)
    async with h.factory() as db:
        for name, status, started_by, ended in (
            ("mine", "completed", OWNER, now),
            ("broken", "failed", OWNER, now),
            ("stopped", "cancelled", OWNER, now),
            ("swept", "completed", "task:sweep", now),
            ("old", "completed", OWNER, now - timedelta(days=2)),
            (None, "completed", OWNER, now),
        ):
            db.add(
                Task(
                    task_id=uuid4().hex,
                    title="Work on it",
                    agent_id=h.agent_id,
                    created_by=OWNER,
                    status=status,
                    completed_at=ended,
                    source_type="deliverable_work",
                    source_ref=document.lineage_id,
                    origin_type="document",
                    origin_id=document.lineage_id,
                    origin_anchor=f"work:work_on:tracker:{name}#1",
                    external_title=name,
                    result_summary="Private result",
                    work_authorization={"by": started_by, "at": now.isoformat()},
                )
            )
        await db.commit()
    hooks = WorkFinishHooks(actions=service)
    await hooks.finish()
    # On the shipped board a notice opens the Agents page at that very work.
    async with h.factory() as db:
        mine = await db.scalar(select(Task.task_id).where(Task.external_title == "mine"))
    target = urlsplit(next(row.href for row in await _notices(h) if row.body.startswith("mine")))
    assert (target.path, target.fragment) == (f"/d/{document.lineage_id}", "agents")
    assert json.loads(parse_qs(target.query)["params"][0]) == {"open_work": f"task:{mine}"}
    # Work on an item without a title names the agent only, never the tracker's key.
    assert not any("tracker" in row.title + row.body for row in await _notices(h))
    assert sorted((row.kind, row.body.split(" \u00b7 ")[0]) for row in await _notices(h))[1:] == [
        ("work.done", "mine"),
        ("work.failed", "broken"),
    ]

    # A retry keeps the attempt number; failing again is a new result, told once.
    async with h.factory() as db:
        await db.execute(
            update(Task)
            .where(Task.external_title == "broken")
            .values(completed_at=datetime.now(UTC) + timedelta(seconds=2))
        )
        await db.commit()
    await hooks.finish()
    await hooks.finish()
    assert [row.kind for row in await _notices(h)].count("work.failed") == 2
    assert len(await _notices(h)) == 4
