"""journal_add_check and journal_export against synthetic nested tools."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest

from tests.unit.journal_skill_platform import GMAIL, Platform
from tests.unit.journal_skill_support import (
    CONVERSATION,
    OWNER_ACTOR,
    create_journal,
    tool_value,
)

JOURNAL = "art_" + "e" * 32
EXPORT = "art_" + "f" * 32


async def add_check(platform: Platform, **inputs: Any) -> dict[str, Any]:
    run = await platform.run(
        "journal_add_check", {"journal": JOURNAL, "agent_id": "riker", **inputs}
    )
    return run.emitted


async def test_add_check_from_recipe_updates_check_allowlist_and_collect_tools(
    tmp_path: Path,
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)

    result = await add_check(platform, check_id="crew-health", recipe="crew-health")

    assert result["changed"] is True and result["tool"] == "builtin:manage_schedules"
    assert result["collect_workflow"] == "updated"
    row = store.query("SELECT recipe_id, tool, interval_minutes, enabled FROM j.checks")
    assert row == [
        {
            "recipe_id": "crew-health",
            "tool": "builtin:manage_schedules",
            "interval_minutes": 60,
            "enabled": True,
        }
    ]
    allowed = store.query("SELECT value FROM j.meta WHERE key = 'allowed_tools'")[0]["value"]
    assert json.loads(allowed) == ["builtin:manage_schedules"]
    assert platform.workflows[collect_id]["steps"][0]["program"]["tools"] == [
        "builtin:data_sql",
        "builtin:manage_schedules",
    ]
    head = store.head
    platform.mutations.clear()

    again = await add_check(platform, check_id="crew-health", recipe="crew-health")

    assert again["changed"] is False and again["collect_workflow"] == "unchanged"
    assert store.head == head and platform.mutations == []


async def test_add_check_turns_a_custom_check_into_a_recipe_and_keeps_its_state(
    tmp_path: Path,
) -> None:
    store = create_journal(tmp_path / "journal.duckdb", allowed_tools=["manage_schedules"])
    store.sql(
        "INSERT INTO j.checks VALUES ('crew-health', 'old', NULL, NULL, NULL, 'manage_schedules', "
        "'{}', 'SELECT 1 WHERE false', false, 30, true, 'riker', NULL, false, NULL, "
        "'ok: 0 items', '2026-01-01 00:00:00+00', 2)",
        actor="riker",
        commit="custom",
    )
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")

    await add_check(platform, check_id="crew-health", recipe="crew-health")

    assert store.query(
        "SELECT recipe_id, tool, last_status, consecutive_failures FROM j.checks"
    ) == [
        {
            "recipe_id": "crew-health",
            "tool": "builtin:manage_schedules",
            "last_status": "ok: 0 items",
            "consecutive_failures": 0,
        }
    ]


async def test_a_check_whose_tool_was_removed_can_be_disabled_by_id(tmp_path: Path) -> None:
    store = create_journal(
        tmp_path / "journal.duckdb", allowed_tools=["builtin:manage_schedules", "mcp:gone:tool"]
    )
    # A definition larger than one query result: disabling must not need to read it.
    store.sql(
        "INSERT INTO j.checks VALUES ('removed', 'old', NULL, NULL, NULL, 'mcp:gone:tool', "
        "'{}', 'SELECT 1 WHERE false -- ' || repeat('x', 300000), false, 30, true, 'riker', "
        "NULL, false, '2026-12-31 10:11:12.345+00', NULL, NULL, 3)",
        actor="riker",
        commit="custom",
    )
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)

    result = await add_check(platform, check_id="removed", enabled=False)

    assert result["changed"] is True and result["collect_workflow"] == "updated"
    assert store.query(
        "SELECT enabled, tool, length(transform_sql) AS size, consecutive_failures, "
        "CAST(expires_at AS VARCHAR) AS expires_at FROM j.checks"
    ) == [
        {
            "enabled": False,
            "tool": "mcp:gone:tool",
            "size": 300024,
            "consecutive_failures": 3,
            "expires_at": "2026-12-31 10:11:12.345+00",
        }
    ]
    assert platform.workflows[collect_id]["steps"][0]["program"]["tools"] == ["builtin:data_sql"]


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"enabled": False}, "there is no check"),
        ({"recipe": "nope"}, "unknown recipe nope"),
        (
            {
                "tool": "manage_schedules",
                "args": {"action": "list"},
                "transform_sql": "SELECT 1",
                "one_shot": True,
            },
            "a one-shot check needs expires_at",
        ),
        ({"tool": "manage_schedules"}, "a custom check needs args"),
        ({"args": {}, "transform_sql": "SELECT 1"}, "a custom check needs tool"),
        (
            {"tool": "mcp:other:list_things", "args": {}, "transform_sql": "SELECT 1"},
            "give its canonical ID and test_payload",
        ),
        (
            {
                "tool": "manage_schedules",
                "args": {"action": "list"},
                "transform_sql": "SELECT 1",
                "empty_pattern": "(",
            },
            "empty_pattern is not a valid regex",
        ),
        # Asking for a sample never calls a tool that is not a read.
        (
            {"tool": "manage_schedules", "args": {"action": "update", "enabled": False}},
            "manage_schedules with these args is not a read",
        ),
        (
            {
                "tool": "manage_schedules",
                "args": {"action": "list"},
                "transform_sql": (
                    "SELECT 'x' AS id, 'note' AS kind, 'x' AS title, NULL AS owner, "
                    "'x' AS source_ref, 'x' AS fingerprint, NULL AS due_at, now() AS next_at, "
                    "'silent' AS urgency, 'not json' AS data FROM raw"
                ),
            },
            "transform_sql fails on the tool's output",
        ),
        (
            {
                "tool": "manage_schedules",
                "args": {"action": "list"},
                "transform_sql": (
                    "SELECT NULL AS id, 'note' AS kind, 'x' AS title, NULL AS owner, "
                    "'x' AS source_ref, 'x' AS fingerprint, NULL AS due_at, now() AS next_at, "
                    "'silent' AS urgency, NULL AS data FROM raw"
                ),
            },
            "rows without id, kind, title or urgency",
        ),
        (
            {"tool": "mcp_other__thing", "args": {}, "transform_sql": "SELECT 1"},
            "not available",
        ),
        (
            {"tool": "manage_schedules", "args": {"action": "delete"}, "transform_sql": "SELECT 1"},
            "manage_schedules with these args is not a read",
        ),
        (
            {
                "tool": "manage_schedules",
                "args": {"action": "list"},
                "transform_sql": "SELECT 'x' AS id, 'event' AS kind FROM raw",
            },
            "transform_sql must be a SELECT over raw returning id, kind, title, owner",
        ),
    ],
)
async def test_add_check_rejects_invalid_checks(
    tmp_path: Path, inputs: dict[str, Any], message: str
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    head = store.head

    with pytest.raises(Exception, match=re.escape(message)):
        await add_check(platform, check_id="c1", **inputs)

    assert store.head == head and platform.mutations == []


LISTING = (
    "Found 1 messages matching 'newer_than:2d':\n\n📧 MESSAGES:\n"
    "  1. Message ID: a1\n     Subject: Parcel ready\n     From: Post <post@example.org>\n"
    "     Web Link: https://mail.example.org/#all/a1\n     Thread ID: t1\n"
)


def gmail_answers(platform: Platform, answer: str) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def search_gmail_messages(**arguments: Any) -> Any:
        calls.append(arguments)
        return tool_value(None, text=answer)

    platform.tools[GMAIL] = search_gmail_messages
    return calls


async def test_add_check_tests_a_text_recipe_on_the_live_tool_output(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    calls = gmail_answers(platform, LISTING)

    result = await add_check(
        platform, check_id="parcels", recipe="gmail-search", params={"query": "parcel"}
    )

    assert calls == [{"query": "parcel", "page_size": 50, "include_headers": True}]
    assert result["changed"] is True and result["tool"] == GMAIL
    assert result["test"]["source"] == "live" and result["test"]["rows"] == 1
    assert result["test"]["sample_rows"][0]["id"] == "parcels:t1"
    [check] = store.query("SELECT args FROM j.checks")
    assert json.loads(check["args"])["_empty_pattern"] == "^No messages found"


async def test_add_check_refuses_output_its_transform_does_not_understand(
    tmp_path: Path,
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    gmail_answers(platform, "1. Msg a1 (thread t1): Parcel ready")
    head = store.head

    with pytest.raises(Exception, match="output not understood"):
        await add_check(
            platform, check_id="parcels", recipe="gmail-search", params={"query": "parcel"}
        )

    assert store.head == head and platform.mutations == []


async def test_a_custom_check_starts_from_a_sample_of_the_tool_output(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    gmail_answers(platform, LISTING)
    head = store.head

    result = await add_check(
        platform, check_id="parcels", tool=GMAIL, args={"query": "parcel {now-2d}"}
    )

    assert result["sample"] == LISTING and result["applied"] is False
    assert store.head == head and platform.mutations == []


async def test_add_check_takes_any_tool_with_its_output_as_test_payload(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)
    other = "mcp:mcp_0000000000bb:list_things"
    transform = (
        "SELECT 'thing:' || x AS id, 'note' AS kind, x AS title, NULL AS owner, x AS source_ref, "
        "x AS fingerprint, NULL AS due_at, now() AS next_at, 'silent' AS urgency, "
        "NULL::JSON AS data FROM (SELECT unnest(regexp_extract_all(payload, 'thing (\\w+)', 1)) "
        "AS x FROM raw WHERE check_id = 'things')"
    )

    result = await add_check(
        platform,
        check_id="things",
        tool=other,
        args={"limit": 5},
        transform_sql=transform,
        empty_pattern="^Nothing here",
        test_payload="Things:\n- thing alpha\n- thing beta\n",
    )

    assert result["test"] == {
        "source": "test_payload",
        "rows": 2,
        "sample_rows": [
            {
                "id": "thing:alpha",
                "kind": "note",
                "title": "alpha",
                "due_at": None,
                "next_at": result["test"]["sample_rows"][0]["next_at"],
                "urgency": "silent",
            },
            {
                "id": "thing:beta",
                "kind": "note",
                "title": "beta",
                "due_at": None,
                "next_at": result["test"]["sample_rows"][1]["next_at"],
                "urgency": "silent",
            },
        ],
        "empty_answer": False,
        "guarded": True,
    }
    [check] = store.query("SELECT tool, args FROM j.checks")
    assert check["tool"] == other
    assert json.loads(check["args"]) == {"limit": 5, "_empty_pattern": "^Nothing here"}
    program = platform.workflows[collect_id]["steps"][0]["program"]
    assert program["tools"] == ["builtin:data_sql", other]


async def test_add_check_keeps_a_concurrent_collect_workflow_change(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)
    read = platform.tools["builtin:get_workflow"]
    reads = 0

    async def read_then_changed_elsewhere(workflow_id: str) -> Any:
        nonlocal reads
        reads += 1
        value = await read(workflow_id)
        if reads == 1:
            # The Journal package rewrites the workflow after this read.
            platform.workflows[collect_id] = {
                **platform.workflows[collect_id],
                "description": "Written by the package.",
            }
        return value

    platform.tools["builtin:get_workflow"] = read_then_changed_elsewhere

    result = await add_check(platform, check_id="crew-health", recipe="crew-health")

    assert result["collect_workflow"] == "updated" and reads == 2
    workflow = platform.workflows[collect_id]
    assert workflow["description"] == "Written by the package."
    assert workflow["steps"][0]["program"]["tools"] == [
        "builtin:data_sql",
        "builtin:manage_schedules",
    ]


@pytest.mark.parametrize(
    ("second", "tools"),
    [
        ({"enabled": False}, ["builtin:data_sql"]),
        ({"recipe": "gmail-search", "params": {"query": "parcel"}}, ["builtin:data_sql", GMAIL]),
    ],
    ids=["disables", "changes_tool"],
)
async def test_a_later_edit_of_the_same_check_decides_the_collect_tools(
    tmp_path: Path, second: dict[str, Any], tools: list[str]
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)
    gmail_answers(platform, LISTING)
    read = platform.tools["builtin:get_workflow"]
    started: list[bool] = []

    async def read_while_another_call_edits(workflow_id: str) -> Any:
        value = await read(workflow_id)
        if not started:
            started.append(True)
            # A second call edits the same check after the first one wrote it.
            await add_check(platform, check_id="crew-health", **second)
        return value

    platform.tools["builtin:get_workflow"] = read_while_another_call_edits

    await add_check(platform, check_id="crew-health", recipe="crew-health")

    assert platform.workflows[collect_id]["steps"][0]["program"]["tools"] == tools


async def test_a_dry_run_shows_the_check_as_it_would_be(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    collect_id = platform.install_collect(JOURNAL, store)
    head = store.head

    result = await add_check(platform, check_id="crew-health", recipe="crew-health", dry_run=True)

    assert (result["changed"], result["applied"]) == (True, False)
    assert result["collect_workflow"] == "updated"
    assert store.head == head
    assert platform.workflows[collect_id]["steps"][0]["program"]["tools"] == ["builtin:data_sql"]


async def test_export_writes_only_when_the_journal_changed(tmp_path: Path) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    platform.documents[EXPORT] = [
        {"artifact_id": EXPORT, "content": "old", "mime_type": "text/markdown"}
    ]

    first = (await platform.run("journal_export", {"journal": JOURNAL, "target": EXPORT})).emitted
    second = (await platform.run("journal_export", {"journal": JOURNAL, "target": EXPORT})).emitted

    assert first["changed"] is True and second["changed"] is False
    assert second["artifact_id"] == first["artifact_id"]
    assert platform.documents[EXPORT][-1]["content"] == "# Journal\n\nNothing open.\n"
    assert len(platform.documents[EXPORT]) == 2


@pytest.mark.parametrize("edited_between_pieces", [False, True])
async def test_export_of_a_journal_larger_than_one_query_result(
    tmp_path: Path, edited_between_pieces: bool
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    store.sql(
        [
            "INSERT INTO j.items SELECT 'rem:' || i, 'reminder', 'Žluťoučký kůň číslo ' || i, "
            f"'lumi', '{OWNER_ACTOR}', 'chat', '{CONVERSATION}', NULL, 'open', 'digest', NULL, "
            "NULL, NULL, NULL, NULL, now(), current_actor(), now(), current_actor(), NULL "
            "FROM range(600) r(i)",
            "INSERT INTO j.events SELECT now(), 'rem:' || i, current_actor(), 'add', NULL "
            "FROM range(600) r(i)",
        ],
        actor="lumi",
        commit="many",
    )
    platform = Platform(tmp_path, {JOURNAL: store}, actor="riker")
    read = platform.tools["builtin:data_sql"]
    reads = 0

    async def read_while_an_item_is_added(**arguments: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads == 2:
            # A new first item shifts every later piece of the text.
            store.sql(
                [
                    "INSERT INTO j.items VALUES ('rem:-', 'reminder', 'Added meanwhile', 'lumi', "
                    f"'{OWNER_ACTOR}', 'chat', '{CONVERSATION}', NULL, 'open', 'digest', NULL, "
                    "NULL, NULL, NULL, NULL, now(), current_actor(), now(), current_actor(), NULL)",
                    "INSERT INTO j.events VALUES (now(), 'rem:-', current_actor(), 'add', NULL)",
                ],
                actor="lumi",
                commit="meanwhile",
            )
        return await read(**arguments)

    if edited_between_pieces:
        platform.tools["builtin:data_sql"] = read_while_an_item_is_added

    result = (await platform.run("journal_export", {"journal": JOURNAL})).emitted

    with duckdb.connect(str(store.path), read_only=True) as connection:
        expected = connection.execute("SELECT markdown FROM v_export_markdown").fetchone()[0]
    assert len(expected.encode()) > 60_000
    [written] = [
        revisions[-1]
        for revisions in platform.documents.values()
        if revisions[-1]["artifact_id"] == result["artifact_id"]
    ]
    assert written["content"] == expected
