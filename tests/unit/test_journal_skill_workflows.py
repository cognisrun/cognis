"""The journal workflow templates validate and render as the engine renders them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.core.management import validate_workflow_definition
from cognis.core.workflow_rendering import WorkflowRenderer
from tests.unit.journal_skill_support import (
    CONVERSATION,
    OWNER_ACTOR,
    JournalStore,
    create_journal,
    skill_text,
)

JOURNAL = "art_" + "d" * 32
TEMPLATES = ["journal-handler", "journal-collect", "journal-export", "journal-review"]


def template(name: str) -> dict[str, Any]:
    definition = json.loads(skill_text(f"workflows/{name}.json"))
    if name == "journal-collect":
        # The Journal package stores the packaged program as the step's code.
        definition["steps"][0]["program"]["code"] = skill_text("programs/collect.py")
    if name == "journal-export":
        definition["steps"][0]["program"]["code"] = skill_text("tools/journal_export.cognis.py")
    return definition


def step(definition: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in definition["steps"] if item["name"] == name)


@pytest.mark.parametrize("name", TEMPLATES)
def test_templates_are_valid_workflows(name: str) -> None:
    definition = template(name)

    normalized = validate_workflow_definition(definition)

    assert normalized["workflow_id"] == name
    for item in definition["steps"]:
        if item["type"] in {"tool_call", "program"}:
            assert item[item["type"]]["allow_side_effects"] is True, item["name"]


@pytest.mark.parametrize("state", ["open", "delivered"])
def test_handler_due_query_renders_and_runs(tmp_path: Path, state: str) -> None:
    # A delivered item with a follow-up time is due again at that time.
    store = create_journal(tmp_path / "journal.duckdb")
    store.sql(
        [
            "INSERT INTO j.items VALUES ('rem:1', 'reminder', 'Call the bank', 'lumi', "
            f"'{OWNER_ACTOR}', 'chat', '{CONVERSATION}', NULL, '{state}', 'digest', NULL, "
            "now() - INTERVAL 1 HOUR, NULL, NULL, NULL, now(), current_actor(), now(), "
            "current_actor(), NULL)",
            "INSERT INTO j.events VALUES (now(), 'rem:1', current_actor(), 'add', NULL)",
        ],
        actor="lumi",
        commit="add",
    )
    context = {
        "vars": {"journal": JOURNAL, "active_days": [1, 2, 3, 4, 5, 6, 7]},
        "task": {"agent_id": "lumi"},
    }
    tool_call = step(template("journal-handler"), "due")["tool_call"]

    args = WorkflowRenderer().render_native(tool_call["args"], context)

    assert args["sources"] == {"j": JOURNAL}
    assert args["params"] == {"agent": "lumi", "active_days": [1, 2, 3, 4, 5, 6, 7]}
    row = due(store, args)
    hour = store.query("SELECT hour(timezone('Europe/Prague', now())) AS h")[0]["h"]
    quiet = hour >= 22 or hour < 7
    assert row["due"] == (0 if quiet else 1)
    assert row["next_wake_at"] != ""
    other = due(store, {**args, "params": {**args["params"], "agent": "laforge"}})
    assert other == {"due": 0, "decisions_only": True, "next_wake_at": "", "triage_rules": ""}


def due(store: JournalStore, args: dict[str, Any]) -> dict[str, Any]:
    return store.sql(args["sql"], args["params"], actor="lumi")["rows"][0]


def test_handler_condition_routes_on_due_count() -> None:
    condition = step(template("journal-handler"), "has_due")["condition"]
    renderer = WorkflowRenderer()

    assert renderer.render_expression(condition["if"], {"steps": {"due": {"outputs": {"due": 2}}}})
    assert not renderer.render_expression(
        condition["if"], {"steps": {"due": {"outputs": {"due": 0}}}}
    )


def test_handler_prompt_names_the_handler_and_journal() -> None:
    prompt = step(template("journal-handler"), "act")["prompt"]

    text = WorkflowRenderer().render_text(
        prompt,
        {
            "vars": {"journal": JOURNAL},
            "task": {"agent_id": "lumi"},
            "steps": {"due": {"outputs": {"due": 1, "decisions_only": False, "triage_rules": ""}}},
        },
    )

    assert f"`{JOURNAL}`" in text and "agent_id = 'lumi'" in text
    assert "triage rules" not in text
    assert (
        "For an item with `source = 'chat'`, before acting read the end of its source "
        "conversation with `read_conversation_messages` (`conversation_id` = `source_ref`"
    ) in text
    assert "only when `source_ref` starts with `conv_`" in text
    assert "read every reference in `data.context`" in text
    assert "delivers to `data.deliver_to` when it is set" in text


def test_triage_items_are_due_and_the_users_triage_rules_reach_the_handler(
    tmp_path: Path,
) -> None:
    store = create_journal(tmp_path / "journal.duckdb")
    rules = 'Write titles in "plain" Czech.\nAdd settled appointments to Bob\'s calendar.'
    store.sql(
        [
            "INSERT INTO j.items VALUES ('chat:!bob:20261207T100000', 'triage', 'Chat: Bob', "
            "'lumi', 'agent:lumi', 'check:matrix-chats', '!bob:example.org', "
            "'2026-12-07T10:00:00Z', 'open', 'silent', NULL, now(), NULL, NULL, NULL, now(), "
            "current_actor(), now(), current_actor(), NULL)",
            # The collector records a triage item it adds as a check, which does not
            # open the handler's batch window (the collector is the handler here).
            "INSERT INTO j.events VALUES (now(), 'chat:!bob:20261207T100000', current_actor(), "
            "'check', 'matrix-chats: add')",
        ],
        actor="lumi",
        commit="add",
    )
    store.sql(
        "INSERT INTO j.meta VALUES ('triage_rules', $rules)",
        {"rules": rules},
        actor=OWNER_ACTOR,
        commit="rules",
    )
    handler = template("journal-handler")
    context = {
        "vars": {"journal": JOURNAL, "active_days": [1, 2, 3, 4, 5, 6, 7]},
        "task": {"agent_id": "lumi"},
    }
    args = WorkflowRenderer().render_native(step(handler, "due")["tool_call"]["args"], context)

    value = store.sql(args["sql"], args["params"], actor="lumi")

    hour = store.query("SELECT hour(timezone('Europe/Prague', now())) AS h")[0]["h"]
    outputs = WorkflowRenderer().render_native(
        step(handler, "due")["tool_call"]["outputs"], {"result": {"value": value}}
    )
    assert outputs["due"] == (0 if hour >= 22 or hour < 7 else 1)
    assert outputs["triage_rules"] == rules
    text = WorkflowRenderer().render_text(
        step(handler, "act")["prompt"], {**context, "steps": {"due": {"outputs": outputs}}}
    )
    assert text.endswith(rules)


HANDLER_CONTEXT = {
    "vars": {"journal": JOURNAL, "active_days": [1, 2, 3, 4, 5, 6, 7]},
    "task": {"agent_id": "lumi"},
}


def item_row(item_id: str, kind: str, urgency: str = "silent") -> str:
    """An open item of lumi that is due now."""
    return (
        f"('{item_id}', '{kind}', '{item_id}', 'lumi', 'agent:lumi', 'check:sweep', NULL, NULL, "
        f"'open', '{urgency}', NULL, now() - INTERVAL 1 MINUTE, NULL, NULL, NULL, now(), "
        "current_actor(), now(), current_actor(), NULL)"
    )


def awake_journal(path: Path, *rows: str, handled_minutes_ago: int | None = None, **meta: str):
    """A journal without quiet hours holding lumi's due items.

    With handled_minutes_ago, lumi handled a triage item that long ago and the
    collector (also lumi) has since written check rows on it.
    """
    store = create_journal(path, collector="lumi", meta={"quiet_hours": "0-0", **meta})
    batch = [
        "INSERT INTO j.items VALUES " + ", ".join(rows),
        "INSERT INTO j.events SELECT now(), id, current_actor(), 'check', NULL FROM j.items",
    ]
    if handled_minutes_ago is not None:
        batch.append(
            "INSERT INTO j.events VALUES (now() - INTERVAL "
            f"{handled_minutes_ago} MINUTE, 'mail:old', 'lumi', 'close', NULL)"
        )
    store.sql(batch, actor="lumi", commit="seed")
    return store


def handler_due(store: JournalStore) -> dict[str, Any]:
    args = WorkflowRenderer().render_native(
        step(template("journal-handler"), "due")["tool_call"]["args"], HANDLER_CONTEXT
    )
    return due(store, args)


def prompt_items(store: JournalStore, outputs: dict[str, Any]) -> list[str]:
    """The ids the act step's own query hands the handler."""
    text = WorkflowRenderer().render_text(
        step(template("journal-handler"), "act")["prompt"],
        {**HANDLER_CONTEXT, "steps": {"due": {"outputs": outputs}}},
    )
    query = text.split("Read your due items:\n\n`", 1)[1].split("`\n", 1)[0]
    return [row["id"] for row in store.query(query)]


def minutes_until(store: JournalStore, wake_at: str) -> float:
    return store.query(
        "SELECT epoch(CAST($t AS TIMESTAMP) - CAST(timezone('UTC', now()) AS TIMESTAMP)) / 60 AS m",
        {"t": wake_at},
    )[0]["m"]


def test_triage_and_events_wait_for_the_batch_interval(tmp_path: Path) -> None:
    store = awake_journal(
        tmp_path / "journal.duckdb",
        item_row("mail:old", "triage") + "," + item_row("mail:new", "triage"),
        item_row("cal:1", "event"),
        handled_minutes_ago=20,
    )

    row = handler_due(store)

    # The collector's check rows on the triage item do not count as handling.
    assert row["due"] == 0
    assert 39 <= minutes_until(store, row["next_wake_at"]) <= 41


def test_a_stale_event_without_next_at_wakes_when_the_batch_opens(tmp_path: Path) -> None:
    stale = (
        "('cal:old', 'event', 'cal:old', 'lumi', 'agent:lumi', 'check:sweep', NULL, NULL, "
        "'open', 'silent', NULL, NULL, NULL, NULL, NULL, now() - INTERVAL 40 DAY, 'lumi', "
        "now() - INTERVAL 40 DAY, 'lumi', NULL)"
    )
    store = awake_journal(
        tmp_path / "journal.duckdb",
        item_row("mail:old", "triage", "silent"),
        handled_minutes_ago=20,
    )
    store.sql(
        [
            f"INSERT INTO j.items VALUES {stale}",
            "INSERT INTO j.events VALUES (now(), 'cal:old', 'lumi', 'check', NULL)",
            "UPDATE j.items SET next_at = NULL, updated_at = now() WHERE id = 'mail:old'",
            "INSERT INTO j.events VALUES (now(), 'mail:old', 'lumi', 'check', NULL)",
        ],
        actor="lumi",
        commit="stale",
    )

    row = handler_due(store)

    assert row["due"] == 0
    assert 39 <= minutes_until(store, row["next_wake_at"]) <= 41


def test_triage_is_due_once_the_interval_passed_or_never_handled(tmp_path: Path) -> None:
    passed = awake_journal(
        tmp_path / "passed.duckdb", item_row("mail:old", "triage"), handled_minutes_ago=61
    )
    never = awake_journal(tmp_path / "never.duckdb", item_row("mail:old", "triage"))

    assert handler_due(passed)["due"] == 1
    assert handler_due(never)["due"] == 1


def test_the_batch_interval_is_a_journal_setting(tmp_path: Path) -> None:
    store = awake_journal(
        tmp_path / "journal.duckdb",
        item_row("mail:old", "triage"),
        handled_minutes_ago=90,
        triage_interval_minutes="120",
    )

    row = handler_due(store)

    assert row["due"] == 0
    assert 29 <= minutes_until(store, row["next_wake_at"]) <= 31


def test_other_due_items_wake_at_once_and_the_run_takes_all_pending_triage(
    tmp_path: Path,
) -> None:
    store = awake_journal(
        tmp_path / "journal.duckdb",
        item_row("mail:old", "triage"),
        item_row("cal:soon", "event", "immediate"),
        item_row("rem:call", "reminder", "immediate"),
        item_row("wait:quote", "waiting_for", "digest"),
        handled_minutes_ago=5,
    )

    row = handler_due(store)

    assert row["due"] == 3
    handed = prompt_items(store, row)
    assert set(handed[:3]) == {"cal:soon", "rem:call", "wait:quote"}
    assert handed[3:] == ["mail:old"]


def test_collect_and_export_inputs_render_from_vars() -> None:
    renderer = WorkflowRenderer()
    context = {"vars": {"journal": JOURNAL, "export": "art_" + "e" * 32}}

    inputs = renderer.render_native(
        step(template("journal-collect"), "collect")["program"]["inputs"], context
    )
    export = renderer.render_native(
        step(template("journal-export"), "export")["program"]["inputs"], context
    )

    assert inputs == {"journal": JOURNAL}
    assert export == {"journal": JOURNAL, "target": "art_" + "e" * 32}
