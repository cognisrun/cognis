"""Work board actions run through the real document action path and engine."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest

from cognis.core.task_queue import _row_to_task_model
from cognis.models.task import TaskStatus
from cognis.store.models import Task
from tests.unit.test_artifact_copy import _builtin_engine
from tests.unit.test_feedback_runtime import OWNER, harness  # noqa: F401
from tests.unit.test_rich_actions_execution import _start
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401

ASSETS = Path(__file__).parents[2] / "cognis/system_skills/work-board"
TEXT = json.loads((ASSETS / "locales/en.json").read_text())
ZONE = "Europe/Prague"


def board(ledger: str, agent: str = "agent-a") -> dict[str, Any]:
    """The board as a setup publishes it: English labels, the ledger and agent bound."""
    raw = (ASSETS / "board.rich.json").read_text()

    def label(match: re.Match[str]) -> str:
        text = TEXT[match[2]]
        text = text.replace("'", "''") if match[1] == "q" else text
        return json.dumps(text)[1:-1]

    raw = re.sub(r"\$\{([tq]):([a-z_]+)\}", label, raw)
    raw = raw.replace("${ledger}", ledger).replace("${timezone}", ZONE)
    return json.loads(raw.replace("${agent}", agent))


def maintain(db: duckdb.DuckDBPyConnection) -> None:
    """Run the manifest's maintain steps in order, as package apply does."""
    manifest = json.loads((ASSETS / "cognis-package.json").read_text())
    (ledger,) = [r for r in manifest["resources"] if r["key"] == "ledger"]
    for step in ledger["maintain"]:
        asset = ASSETS / step["sql"]["$asset"]
        statements = (
            json.loads(asset.read_text()) if asset.suffix == ".json" else [asset.read_text()]
        )
        for statement in statements:
            db.execute(statement)


def new_ledger(path: Path) -> duckdb.DuckDBPyConnection:
    """An empty v4 ledger attached as `w` with the engineering preset, as a setup creates it."""
    db = duckdb.connect()
    db.execute(f"ATTACH '{path}' AS w")
    db.execute("USE w")
    # data_sql defines these per call; views only bind to them.
    db.execute("CREATE TEMP MACRO current_actor() AS 'agent-a'")
    db.execute((ASSETS / "schema.sql").read_text())
    db.execute("INSERT INTO meta VALUES ('schema_version', '4'), ('presets', '[\"engineering\"]')")
    manifest = json.loads((ASSETS / "cognis-package.json").read_text())
    (settings,) = [r for r in manifest["resources"] if r["key"] == "settings"]
    for key, value in settings["rows"].items():
        if key.startswith("preset_engineering"):
            db.execute(
                "INSERT INTO meta VALUES (?, ?)", [key, (ASSETS / value["$asset"]).read_text()]
            )
    maintain(db)
    return db


def ledger_file(path: Path, reviews: dict[str, int] | None = None) -> None:
    """A swept ledger with two open items, written by the board agent.

    ``reviews`` adds review requests: title to age in days."""
    with new_ledger(path) as db:
        db.execute(
            "INSERT INTO meta VALUES ('agent', 'agent-a'), ('timezone', ?), ('sources', '[]')",
            [ZONE],
        )
        rows = (
            ("tracker:a#1", "pr", "changes_requested", "needs_you", "Fix the export", None, None),
            ("mail:m1", "ask", "unanswered", "needs_you", "Can you review?", None, None),
            # Marked done, then changed in its source: shown again, and no other
            # item's action may touch it.
            (
                "tracker:b#2",
                "pr",
                "approved_failing",
                "needs_you",
                "Changed after done",
                "done",
                "old",
            ),
            *(
                (f"tracker:r#{number}", "review_request", "waiting", "needs_you", title, None, None)
                for number, title in enumerate(reviews or {}, 1)
            ),
        )
        for key, kind, status, lane, title, person_state, person_fp in rows:
            db.execute(
                "INSERT INTO items (id, kind, title, lane, fingerprint, sweep_id, first_seen_at, "
                "last_seen_at, swept_at, sweep_check, person_state, person_fingerprint) VALUES "
                "(?, ?, ?, ?, md5(?), 'sw_1', now(), now(), now(), md5('||||'), ?, md5(?))",
                [key, kind, title, lane, key + status, person_state, person_fp],
            )
            db.execute(
                "INSERT INTO links (item_id, system, kind, key, url, title, state, role, "
                "first_seen_at, last_seen_at, source, fingerprint) VALUES "
                "(?, 'tracker', ?, ?, 'https://example.org/1', ?, ?, 'origin', now(), now(), 'tracker', md5(?))",
                [key, kind, key, title, status, key + status],
            )
        for title, days in (reviews or {}).items():
            db.execute(
                "UPDATE items SET first_seen_at = now() - to_days(?) WHERE title = ?", [days, title]
            )
        # As the sweep's merge ends: it stores the focus the pages read.
        for statement in json.loads((ASSETS / "refresh.json").read_text()):
            db.execute(statement)


@pytest.mark.asyncio
async def test_done_drop_snooze_and_undo_round_trip_into_the_history(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    document = await publish(h, body=board(source.source.content_ref))
    engine = await _builtin_engine(h, tmp_path)
    base = f"/api/v1/deliverables/{document.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(name: str, key: str, **body: Any) -> dict[str, Any]:
        admitted = await client.post(
            f"{base}/actions/{name}/runs",
            headers=headers,
            json={"idempotency_key": f"{name}-{key}", **body},
        )
        assert admitted.status_code == 200, admitted.text
        async with h.factory() as db:
            task = _row_to_task_model(await db.get(Task, admitted.json()["task_id"]))
        task = await _start(h, task)
        workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
        done = await engine.execute_workflow(task, workflow)
        assert done.status == TaskStatus.COMPLETED, str(done.workflow_state.step_outputs)[-3000:]
        return admitted.json()

    async def lane() -> list[str]:
        shown = await client.get(f"{base}/data", headers=headers, params={"page": "overview"})
        assert shown.status_code == 200, shown.text
        tables = [
            block["fields"]["rows"]
            for block in shown.json()["blocks"].values()
            if "rows" in block.get("fields", {})
        ]
        # Open items only: the rows with a bucket (not what was resolved since yesterday).
        return sorted(row["key"] for rows in tables for row in rows if "bucket" in row)

    every = ["mail:m1", "tracker:a#1", "tracker:b#2"]
    assert await lane() == every
    done = await run("done", "1", inputs={"key": "tracker:a#1"}, item_label="Fix the export")
    dropped = await run("drop", "1", inputs={"key": "mail:m1"}, item_label="Can you review?")
    assert await lane() == ["tracker:b#2"]

    await run("undone", "1", undo_of=done["run_id"])
    await run("undrop", "1", undo_of=dropped["run_id"])
    assert await lane() == every

    snoozed = await run(
        "snooze", "1", inputs={"key": "tracker:a#1", "until": "2099-01-05T08:00:00Z"}
    )
    assert await lane() == ["mail:m1", "tracker:b#2"]
    await run("unsnooze", "1", undo_of=snoozed["run_id"])
    assert await lane() == every

    history = await client.get(
        f"{base}/action-runs", headers=headers, params={"mine": "true", "limit": 20}
    )
    names = [item["action"] for item in history.json()["items"]]
    assert sorted(names) == sorted(["done", "drop", "undone", "undrop", "snooze", "unsnooze"])


@pytest.mark.asyncio
async def test_tracked_moves_an_item_to_watch_with_where_and_undo_brings_it_back(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    with duckdb.connect(str(path)) as db:
        db.execute(
            "INSERT INTO meta VALUES ('sources', $sources) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            {
                "sources": '[{"id": "tracker", "agent": "agent-a"}, {"id": "ops", "agent": "agent-a"}]'
            },
        )
        db.execute(
            "INSERT INTO items (id, kind, family, title, lane, fingerprint, sweep_id, first_seen_at, "
            "last_seen_at, swept_at, sweep_check) VALUES ('ops:disk', 'alert', 'signal', 'Disk full', "
            "'watch', md5('ops:disk'), 'sw_1', now(), now(), now(), md5('||||'))"
        )
        db.execute(
            "INSERT INTO links (item_id, system, kind, key, url, title, state, role, first_seen_at, "
            "last_seen_at, source, fingerprint) VALUES ('ops:disk', 'ops', 'alert', 'ops:disk', "
            "'https://example.org/2', 'Disk full', 'firing_warning', 'origin', now(), now(), 'ops', "
            "md5('ops:disk'))"
        )
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    document = await publish(h, body=board(source.source.content_ref))
    engine = await _builtin_engine(h, tmp_path)
    base = f"/api/v1/deliverables/{document.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(
        name: str, *, status: TaskStatus = TaskStatus.COMPLETED, **body: Any
    ) -> dict[str, Any]:
        admitted = await client.post(
            f"{base}/actions/{name}/runs",
            headers=headers,
            json={"idempotency_key": f"{name}-{body.get('inputs')}", **body},
        )
        assert admitted.status_code == 200, admitted.text
        async with h.factory() as db:
            task = _row_to_task_model(await db.get(Task, admitted.json()["task_id"]))
        task = await _start(h, task)
        workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
        done = await engine.execute_workflow(task, workflow)
        assert done.status == status, str(done.workflow_state.step_outputs)[-3000:]
        return {**admitted.json(), "outputs": str(done.workflow_state.step_outputs)}

    async def shown() -> tuple[dict[str, dict[str, Any]], str]:
        page = await client.get(f"{base}/data", headers=headers, params={"page": "overview"})
        assert page.status_code == 200, page.text
        blocks = page.json()["blocks"].values()
        rows = {
            row["key"]: row
            for block in blocks
            for row in block.get("fields", {}).get("rows", [])
            if "bucket" in row
        }
        # Your day: the first decision, then the summary line.
        (day,) = [
            b["fields"]["content"]
            for b in blocks
            if isinstance(b.get("fields", {}).get("content"), str)
        ]
        return rows, day

    rows, _ = await shown()
    assert rows["mail:m1"]["bucket"] == "triage"
    assert rows["mail:m1"]["can_track"] is True
    tracked = await run("track", inputs={"key": "mail:m1", "where": "todo list"})
    rows, dek = await shown()
    assert rows["mail:m1"]["bucket"] == "watch"
    assert rows["mail:m1"]["note"] == "Tracked in todo list"
    assert rows["mail:m1"]["can_track"] is False
    assert "1 to watch" in dek
    await run("untrack", undo_of=tracked["run_id"])
    rows, _ = await shown()
    assert rows["mail:m1"]["bucket"] == "triage"
    # A signal is never tracked elsewhere, also when the action is called directly.
    signal = rows["ops:disk"]
    assert signal["can_track"] is False
    refused = await run("track", status=TaskStatus.FAILED, inputs={"key": "ops:disk", "where": "x"})
    assert "A signal cannot be tracked elsewhere." in refused["outputs"]
    rows, _ = await shown()
    assert (rows["ops:disk"]["bucket"], rows["ops:disk"]["note"]) == (
        signal["bucket"],
        signal["note"],
    )


@pytest.mark.asyncio
async def test_reopen_brings_a_closed_item_back_and_undo_closes_it_again(actions, tmp_path):  # noqa: F811
    h, service, client = actions
    path = tmp_path / "work-board.duckdb"
    ledger_file(path)
    with duckdb.connect(str(path)) as db:
        db.execute(
            "UPDATE links SET prev_state = state, state = 'gone', fingerprint = md5('gone') "
            "WHERE key = 'mail:m1'"
        )
        db.execute(
            "UPDATE items SET lane = 'done', updated_at = now(), swept_at = now(), "
            "fingerprint = md5('gone') WHERE id = 'mail:m1'"
        )
    source = await h.source(path.read_bytes(), "application/vnd.duckdb", "work-board.duckdb")
    document = await publish(h, body=board(source.source.content_ref))
    engine = await _builtin_engine(h, tmp_path)
    base = f"/api/v1/deliverables/{document.deliverable_id}"
    headers = {"x-test-user": OWNER}

    async def run(name: str, **body: Any) -> dict[str, Any]:
        admitted = await client.post(
            f"{base}/actions/{name}/runs", headers=headers, json={"idempotency_key": name, **body}
        )
        assert admitted.status_code == 200, admitted.text
        async with h.factory() as db:
            task = _row_to_task_model(await db.get(Task, admitted.json()["task_id"]))
        task = await _start(h, task)
        workflow = await service.registry.get(task.workflow_id, owner_email=OWNER)
        done = await engine.execute_workflow(task, workflow)
        assert done.status == TaskStatus.COMPLETED, str(done.workflow_state.step_outputs)[-3000:]
        return admitted.json()

    async def resolved() -> bool:
        page = await client.get(f"{base}/data", headers=headers, params={"page": "overview"})
        assert page.status_code == 200, page.text
        return any(
            row.get("key") == "mail:m1" and row.get("can_reopen")
            for block in page.json()["blocks"].values()
            for row in block.get("fields", {}).get("rows", [])
        )

    assert await resolved()
    reopened = await run("reopen", inputs={"key": "mail:m1"}, item_label="Can you review?")
    assert not await resolved()
    await run("unreopen", undo_of=reopened["run_id"])
    assert await resolved()
