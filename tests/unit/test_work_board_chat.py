"""The Work board's chat: the document chat, run by the real agent loop with a scripted model."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.core.agent_loop import StepContext, direct_chat_inference_contract
from cognis.core.deliverable_writes import publish_human_rich_document
from cognis.core.document_chat import conversation_id_for
from cognis.core.document_people import PersonGrantRequest, set_person
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.core.session import _to_conversation_model
from cognis.core.step_profiles import StepProfileRegistry
from cognis.core.task_queue import _row_to_task_model
from cognis.core.untrusted_content import unwrap_untrusted_tool_output
from cognis.models.agent import AgentDefinition
from cognis.models.task import TaskStatus
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import Conversation, DeliverableActionRun, DeliverableRow, Task
from cognis.store.queries import get_artifact_lineage_head, get_deliverable_lineage_head
from cognis.tools.registry import ToolRegistry
from tests.unit.package_env import OWNER as SETUP_OWNER
from tests.unit.package_env import package_env
from tests.unit.test_agent_loop import _SessionStub
from tests.unit.test_artifact_copy import _builtin_engine
from tests.unit.test_document_chat import (  # noqa: F401 - fixture
    _bound_conversation,
    chat,
    message,
    share_headers,
    url,
)
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401 - fixture
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import BOARD, config, set_up
from tests.unit.test_package_work_board_actions import board, ledger_file, new_ledger
from tests.unit.test_package_work_board_update import (  # noqa: F401 - fixture
    board_payload,
    bundled_release,
)
from tests.unit.test_project_apps import seed_project
from tests.unit.test_rich_actions_execution import _start
from tests.unit.test_step_profile_enforcement import _call, _loop, _RecordingRouter, _ScriptedLLM

pytestmark = pytest.mark.asyncio

MONDAY = "2099-01-05T08:00:00+01:00"
STATE = "SELECT id, person_state, snoozed_until IS NOT NULL FROM items ORDER BY id"


async def publish_board(h: Any, path: Path) -> tuple[DeliverableRow, str]:
    """The board over a ledger file, published as a setup publishes it: outside a chat.

    Returns the document and its data file."""
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    row = await publish_human_rich_document(
        session_factory=h.factory,
        artifact_store=h.store,
        owner_email=OWNER,
        execution_agent_id=h.agent_id,
        payload=board(source.source.content_ref, h.agent_id),
        deliverable_id="dlv_" + uuid4().hex,
    )
    return row, source.source.content_ref


async def ledger_rows(h: Any, ledger: str, query: str, tmp_path: Path) -> list[Any]:
    """What the board's current data file holds."""
    async with h.factory() as db:
        record = await get_artifact_lineage_head(db, ledger)
    content, _ = await h.store.async_load(record.namespace, record.object_id, record.filename)
    path = tmp_path / f"read-{uuid4().hex}.duckdb"
    path.write_bytes(content)
    with duckdb.connect(str(path), read_only=True) as db:
        return db.execute(query).fetchall()


class ScriptedModel(_ScriptedLLM):
    """A model whose next call may depend on the results it has read."""

    def __init__(self, script: Callable[[dict[str, Any]], Iterator[dict[str, Any]]]) -> None:
        super().__init__([])
        self.calls = script(self.results)


async def run_turn(
    h: Any, service: Any, client: Any, row: Any, model: ScriptedModel, *, turn_id: str | None = None
) -> None:
    """Run a turn of the owner's chat in the agent loop: one new message, or ``turn_id``."""
    if turn_id is None:
        conversation_id, turn_id = await _bound_conversation(h, client, row, {"x-test-user": OWNER})
    else:
        conversation_id = conversation_id_for(
            row.lineage_id, f"user:{OWNER}", h.agent_id, surface="owner"
        )
    async with h.factory() as db:
        conversation = _to_conversation_model(await db.get(Conversation, conversation_id))
    step, surface = direct_chat_inference_contract(conversation.context.platform_data)
    loop = _loop(model, _RecordingRouter())
    loop._step_profile_registry = StepProfileRegistry()
    loop.configure_document_chat(service)
    output = await loop.run_step(
        StepContext(
            step_definition=step,
            session=_SessionStub(
                session_id="session-chat",
                intaris_session_id="session-chat",
                mnemory_session_id=None,
                user_email=OWNER,
                agent_id=h.agent_id,
                conversation_id=conversation_id,
            ),
            conversation=conversation,
            agent=AgentDefinition(agent_id=h.agent_id, owner_email=OWNER, name="Board agent"),
            tool_registry=ToolRegistry(),
            controller_tool_surface=surface,
            turn_id=turn_id,
        )
    )
    assert output is not None and output.error is None, output


async def finish_runs(h: Any, service: Any, engine: Any) -> list[DeliverableActionRun]:
    """Run the workflow of every admitted action, as the queue does."""
    from sqlalchemy import select

    async with h.factory() as db:
        runs = list(
            await db.scalars(select(DeliverableActionRun).order_by(DeliverableActionRun.created_at))
        )
        waiting = [await db.get(Task, run.task_id) for run in runs]
    for task in waiting:
        if task.status in {"completed", "failed"}:
            continue
        started = await _start(h, _row_to_task_model(task))
        workflow = await service.actions.registry.get(started.workflow_id, owner_email=OWNER)
        done = await engine.execute_workflow(started, workflow)
        assert done.status == TaskStatus.COMPLETED, str(done.workflow_state.step_outputs)[-2000:]
    return runs


async def test_the_chat_snoozes_two_items_and_closes_one_and_the_board_can_undo_it(
    chat,  # noqa: F811
    tmp_path: Path,
) -> None:
    h, service, client = chat
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    row, ledger = await publish_board(h, path)
    engine = await _builtin_engine(h, tmp_path)

    def script(results: dict[str, Any]) -> Iterator[dict[str, Any]]:
        def read(call_id: str, words: str) -> dict[str, Any]:
            arguments = {"part": "data", "page": "overview", "find": words}
            return _call(call_id, "document_read", arguments)

        def key(call_id: str) -> str:
            read = json.loads(unwrap_untrusted_tool_output(results[call_id]))
            found = json.loads(read["content"])
            assert found["not_current"] == []
            (match,) = found["rows"]
            return match["row"]["key"]

        yield read("find-1", "fix EXPORT")
        yield read("find-2", "you review?")
        yield read("find-3", "changed after")
        for number in (1, 2):
            inputs = {"key": key(f"find-{number}"), "until": MONDAY}
            yield _call(
                f"act-{number}", "document_action_run", {"action": "snooze", "inputs": inputs}
            )
        inputs = {"key": key("find-3")}
        yield _call("act-3", "document_action_run", {"action": "done", "inputs": inputs})
        # What the person presses, never the chat: applying a proposal and board records.
        for action in ("apply_proposal", "source_group", "record_work", "undone"):
            yield _call(f"no-{action}", "document_action_run", {"action": action, "inputs": {}})
        yield _call("no-sql", "data_sql", {"sql": "SELECT 1"})

    model = ScriptedModel(script)
    before = await ledger_rows(h, ledger, STATE, tmp_path)
    await run_turn(h, service, client, row, model)
    runs = await finish_runs(h, service, engine)

    offered = set(model.tool_names[0])
    assert {"document_read", "document_action_run"} <= offered
    assert not offered & {"document_revise", "data_sql", "artifact_write"}
    for action in ("apply_proposal", "source_group", "record_work", "undone"):
        refused = json.loads(unwrap_untrusted_tool_output(model.results[f"no-{action}"]))
        assert refused["code"] == "action_not_declared"
    assert model.results["no-sql"]["reason"] == "tool_not_in_profile"
    assert [(run.action, run.inputs["key"], run.triggered_by) for run in runs] == [
        ("snooze", "tracker:a#1", f"user:{OWNER}"),
        ("snooze", "mail:m1", f"user:{OWNER}"),
        ("done", "tracker:b#2", f"user:{OWNER}"),
    ]
    assert before == [
        ("mail:m1", None, False),
        ("tracker:a#1", None, False),
        ("tracker:b#2", "done", False),
    ]
    assert await ledger_rows(h, ledger, STATE, tmp_path) == [
        ("mail:m1", None, True),
        ("tracker:a#1", None, True),
        ("tracker:b#2", "done", False),
    ]

    headers = {"x-test-user": OWNER}
    base = f"/api/v1/deliverables/{row.deliverable_id}"

    async def open_items() -> list[str]:
        # What the board shows, with the time a busy test host needs.
        async with h.factory() as db:
            head = await get_deliverable_lineage_head(db, row.lineage_id)
        await hydrate_deliverable_payload(head, h.store)
        shown = await service.data.evaluate(head, {}, page="overview", strict=True, timeout=60)
        return sorted(
            item["key"]
            for block in shown.blocks.values()
            for item in block.fields.get("rows") or []
            if "bucket" in item
        )

    assert await open_items() == []
    # Undo as the board's button does it: on the person's own run.
    for run, inverse in zip(runs, ("unsnooze", "unsnooze", "undone"), strict=True):
        undone = await client.post(
            f"{base}/actions/{inverse}/runs",
            headers=headers,
            json={"idempotency_key": uuid4().hex, "undo_of": run.run_id},
        )
        assert undone.status_code == 200, undone.text
    await finish_runs(h, service, engine)
    assert await open_items() == ["mail:m1", "tracker:a#1", "tracker:b#2"]


async def test_the_agent_learns_what_each_action_takes_and_where_to_read(
    chat,  # noqa: F811
    tmp_path: Path,
) -> None:
    h, _service, client = chat
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    row, _ = await publish_board(h, path)
    sent = await client.post(url(row, "/messages"), headers={"x-test-user": OWNER}, json=message())
    assert sent.status_code == 200, sent.text
    notice = h.scheduler.calls[-1]["contextual_messages"][0]["content"]
    assert "- snooze [Snooze]: key (Item; text), remind (" in notice
    assert "apply_proposal" not in notice and "record_work" not in notice
    assert "Pages: overview, board, updates, recap, areas, agents, sources." in notice


async def test_a_meeting_is_processed_only_while_the_board_offers_it(tmp_path: Path) -> None:
    """The board hides the button then; the action itself refuses a chat or a stale page."""
    step = board("ledger")["actions"]["process_meeting"]["workflow"]["steps"][0]
    params = {"event_id": "standup", "notes": "Agreed."}

    def process(db: duckdb.DuckDBPyConnection) -> None:
        for statement in step["tool_call"]["args"]["sql"]:
            db.execute(statement, {k: v for k, v in params.items() if f"${k}" in statement})

    with new_ledger(tmp_path / "meeting.duckdb") as db:
        db.execute(
            "INSERT INTO events (id, calendar, starts_at, title, item_ids, last_seen_at) VALUES "
            "('standup', 'work', now() - INTERVAL 1 HOUR, 'Standup', '[]', now()), "
            "('past', 'work', now() - INTERVAL 3 DAY, 'Past', '[]', now())"
        )
        process(db)
        with pytest.raises(duckdb.Error, match="already processed"):
            process(db)
        params["event_id"] = "past"
        with pytest.raises(duckdb.Error, match="more than two days ago"):
            process(db)
        assert db.execute("SELECT count(*) FROM proposals").fetchone() == (1,)


async def test_the_chat_runs_only_actions_that_the_board_has_a_button_for() -> None:
    document = board("ledger")
    shown = json.dumps({k: v for k, v in document.items() if k not in {"actions", "chat"}})
    assert [name for name in document["chat"]["actions"] if f'"{name}"' not in shown] == []


async def test_who_may_not_press_the_boards_buttons_sees_no_chat_and_is_refused(
    chat,  # noqa: F811
    tmp_path: Path,
) -> None:
    h, _service, client = chat
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    row, _ = await publish_board(h, path)
    async with h.factory() as db:
        await set_person(
            db,
            OWNER,
            "deliverable",
            row.deliverable_id,
            PersonGrantRequest(principal_email=OTHER, expected_version=0),
        )
        await db.commit()
    reader = {"x-test-user": OTHER}
    state = await client.get(url(row), headers=reader)
    assert state.json()["available"] is False
    refused = await client.post(url(row, "/messages"), headers=reader, json=message())
    assert refused.status_code == 403, refused.text
    stranger = {"x-test-user": "stranger@test.invalid"}
    assert (await client.get(url(row), headers=stranger)).status_code == 404
    link, _ = await share_headers(h, client, row, allow_actions=False, guest=True)
    public = "/api/v1/public/feedback/chat"
    shown = await client.get(public, headers=link)
    assert shown.json()["available"] is False
    refused = await client.post(
        f"{public}/messages?deliverable_id={row.deliverable_id}", headers=link, json=message()
    )
    assert refused.status_code == 403, refused.text
    assert h.scheduler.calls == []


@pytest.mark.parametrize("bundled_release", ["0_2_41", "0_2_42"], indirect=True)
async def test_a_board_gets_its_chat_through_the_update_and_still_updates_after_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811
) -> None:
    async def update(env: Any, configuration_id: str) -> str:
        bundled_packages.cache_clear()
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        service = await make_service(env)
        plan = await service.create_plan(
            SETUP_OWNER,
            PackagePlanRequest.model_validate(
                {"package_id": BOARD, "configuration_id": configuration_id, "action": "configure"}
            ),
        )
        applied = await service.apply_plan(SETUP_OWNER, plan.plan_id, plan.plan_hash)
        assert applied.status == "applied", applied
        return next(op.action for op in plan.operations if op.resource_key == "board")

    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=config())
        assert "chat" not in await board_payload(env, resources["board"])

        monkeypatch.undo()
        assert await update(env, configuration_id) == "update"
        declared = (await board_payload(env, resources["board"]))["chat"]
        assert declared["greeting"].startswith("Ask about your work")
        assert (declared["guests"], declared["allow_revisions"]) == ("hidden", False)
        async with env.factory() as db:
            head = await get_deliverable_lineage_head(db, resources["board"])
        # The profile the chat runs under cannot be deleted while the board declares it.
        assert head.render_metadata["chat_step_profile"] == "system:document-chat"

        later = tmp_path / "later"
        shutil.copytree(package_manifest.BUNDLED_ROOT / "work-board", later / "work-board")
        manifest = later / "work-board/cognis-package.json"
        release = json.loads(manifest.read_text())
        release["version"] = "9.0.0"
        manifest.write_text(json.dumps(release))
        changelog = later / "work-board/CHANGELOG.md"
        changelog.write_text(
            changelog.read_text().replace(
                "## [", "## [9.0.0] - 2099-01-01\n\n### Changed\n- x\n\n## [", 1
            )
        )
        words = later / "work-board/locales/en.json"
        texts = json.loads(words.read_text())
        words.write_text(json.dumps({**texts, "chat_greeting": "A later greeting."}))
        monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", later)
        assert await update(env, configuration_id) == "update"
        assert (await board_payload(env, resources["board"]))["chat"]["greeting"] == (
            "A later greeting."
        )
    bundled_packages.cache_clear()
