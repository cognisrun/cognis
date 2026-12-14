"""The Journal package's dashboard: valid Rich, working queries and actions, per language."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest

from cognis.core.packages.config_schema import validate_config
from cognis.core.packages.locales import package_catalogs, with_language_field
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.planner import PlanContext, Planner
from cognis.core.rich_evaluation import execute_query
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.models.deliverable import normalize_required_rich_payload
from tests.unit.journal_skill_support import (
    OWNER,
    OWNER_ACTOR,
    JournalStore,
    SQLFailure,
    create_journal,
    skill_text,
)

JOURNAL = "art_" + "a" * 32
LANGUAGES = ["en", "cs"]


def strings(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def queries(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        if isinstance(value.get("query"), str):
            yield value["query"]
        for item in value.values():
            yield from queries(item)
    elif isinstance(value, list):
        for item in value:
            yield from queries(item)


@pytest.fixture
def store(tmp_path: Path) -> JournalStore:
    journal = create_journal(tmp_path / "journal.duckdb", meta={"timezone": "Europe/Prague"})
    journal.sql(
        [
            "INSERT INTO j.items VALUES "
            f"('rem:1', 'reminder', 'Call the bank', 'riker', '{OWNER_ACTOR}', 'task', NULL, NULL, "
            "'open', 'digest', NULL, now(), NULL, NULL, NULL, now(), current_actor(), now(), "
            "current_actor(), NULL), "
            "('wait:1', 'waiting_for', 'Quote', 'riker', 'ext:Plumber', 'task', NULL, NULL, "
            "'open', 'digest', NULL, NULL, NULL, NULL, NULL, now(), current_actor(), now(), "
            "current_actor(), NULL)",
            "INSERT INTO j.events SELECT now(), id, current_actor(), 'add', NULL FROM j.items",
        ],
        actor="riker",
        commit="seed",
    )
    return journal


def rendered(language: str) -> dict[str, Any]:
    """The dashboard the Journal package publishes for this journal (Rich-validated)."""
    package = bundled_packages()["cognis.journal"]
    planner = Planner(
        session_factory=None,
        artifact_store=None,
        package=package,
        context=PlanContext(
            owner_email=OWNER,
            plan_id="pplan_dashboard",
            action="configure",
            configuration=None,
            ledger={},
        ),
    )
    config, _widgets = validate_config(
        with_language_field(
            package.manifest.config_schema,
            package_catalogs(package.manifest, package.files),
            None,
        ),
        {
            "collector": {"agent_id": "riker"},
            "handlers": [{"agent_id": "riker"}, {"agent_id": "lumi"}],
            "timezone": "Europe/Prague",
            "language": language,
        },
    )
    context = planner.base_context(config)
    context["res"] = {"journal": {"id": JOURNAL}}
    document, _source, _language = planner.render_document(
        package.manifest.resource("dashboard"), context
    )
    normalize_required_rich_payload(json.loads(json.dumps(document)))
    return document


def test_label_tables_cover_every_template_key() -> None:
    labels = {
        language: json.loads(skill_text(f"locales/{language}.json")) for language in LANGUAGES
    }
    template = skill_text("dashboard/dashboard.rich.json")
    used = {
        part.split("}", 1)[0] for marker in ("${t:", "${q:") for part in template.split(marker)[1:]
    }

    assert sorted(labels) == sorted(LANGUAGES)
    for language, table in labels.items():
        assert set(table) == used | {"locale"}, language


def journal_item(item_id: str, kind: str, state: str, notes: str | None = None) -> str:
    closed = "now() - INTERVAL 4 SECOND" if state in ("done", "dropped") else "NULL"
    note = "NULL" if notes is None else f"'{notes}'"
    return (
        f"('{item_id}', '{kind}', '{item_id}', 'lumi', 'agent:lumi', 'check:sweep', NULL, NULL, "
        f"'{state}', 'silent', NULL, NULL, NULL, NULL, {note}, now(), 'lumi', now(), 'lumi', "
        f"{closed})"
    )


def test_activity_page_counts_runs_idle_runs_noise_and_snoozes(tmp_path: Path) -> None:
    journal = create_journal(tmp_path / "journal.duckdb", meta={"timezone": "Europe/Prague"})
    journal.sql(
        [
            "INSERT INTO j.items VALUES "
            + ", ".join(
                [
                    journal_item("mail:1", "triage", "done"),
                    journal_item("mail:2", "triage", "dropped"),
                    journal_item("mail:3", "triage", "done", "duplicate of mail:1"),
                    journal_item("rem:2", "reminder", "open"),
                    journal_item("cal:1", "event", "snoozed"),
                ]
            ),
            # Run 1 closes and drops triage, run 4 closes a duplicate: nothing for the
            # person. Run 2 adds a reminder; run 3 snoozes an event and notifies.
            "INSERT INTO j.events VALUES "
            "(now() - INTERVAL 4 SECOND, 'mail:1', 'lumi', 'close', NULL), "
            "(now() - INTERVAL 4 SECOND, 'mail:2', 'lumi', 'drop', NULL), "
            "(now() - INTERVAL 3 SECOND, 'rem:2', 'lumi', 'add', NULL), "
            "(now() - INTERVAL 2 SECOND, 'cal:1', 'lumi', 'snooze', NULL), "
            "(now() - INTERVAL 1 SECOND, 'mail:3', 'lumi', 'close', NULL), "
            # The collector's and the person's writes are not handler runs.
            f"(now() - INTERVAL 1 SECOND, 'rem:2', '{OWNER_ACTOR}', 'update', NULL)",
            "INSERT INTO j.events SELECT now(), id, 'lumi', 'check', NULL FROM j.items",
            "INSERT INTO j.notify_log VALUES "
            "(now() - INTERVAL 2 SECOND, 'cal:1', 'preferred_channel', 'digest', NULL)",
        ],
        actor="lumi",
        commit="seed",
    )
    page = next(item for item in rendered("en")["pages"] if item["id"] == "activity")
    query = next(block for block in page["blocks"] if block["type"] == "data_table")["rows"][
        "query"
    ]
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(f"ATTACH '{journal.path}' AS journal (READ_ONLY)")

    cursor = connection.execute(query)
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    assert [
        {key: row[key] for key in ("agent", "runs", "idle_pct", "dropped", "duplicates", "snoozes")}
        for row in rows
    ] == [{"agent": "lumi", "runs": 4, "idle_pct": 50, "dropped": 1, "duplicates": 1, "snoozes": 1}]


@pytest.mark.parametrize("language", LANGUAGES)
async def test_rendered_dashboard_has_no_placeholders_and_every_query_runs(
    tmp_path: Path, store: JournalStore, language: str
) -> None:
    payload = rendered(language)
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(f"ATTACH '{store.path}' AS journal (READ_ONLY)")
    found = list(queries(payload["pages"]))

    assert not [text for text in strings(payload) if "${" in text]
    assert payload["params"]["agent"]["options"] == ["lumi", "riker"]
    for query in found:
        params = {
            name: value
            for name, value in {"search": "", "agent": ["riker"], "garden_period": "week"}.items()
            if f"${name}" in query
        }
        connection.execute(query, params).fetchall()
    assert len(found) >= 10


def test_garden_filters_accomplishments_and_groups_the_year_by_week() -> None:
    page = rendered("en")["pages"][-1]
    assert page["id"] == "garden"
    _, _, garden, summary, table = page["blocks"]

    with duckdb.connect() as connection:
        connection.execute("CREATE SCHEMA journal")
        connection.execute(
            "CREATE TABLE journal.items (id VARCHAR, kind VARCHAR, title VARCHAR, "
            "closed_at TIMESTAMPTZ, state VARCHAR, notes VARCHAR, updated_by VARCHAR)"
        )
        connection.execute(
            "CREATE TABLE journal.events (item_id VARCHAR, ts TIMESTAMPTZ, actor VARCHAR, action VARCHAR)"
        )
        connection.execute("BEGIN TRANSACTION")
        # Freeze the evaluation clock in the queries to test local boundaries independently
        # of the day the suite runs. In Prague it is Monday, December 7.
        now = "TIMESTAMPTZ '2026-12-06 23:30:00+00'"
        connection.execute(
            "INSERT INTO journal.items VALUES "
            "('old1', 'reminder', 'Old 1', '2025-11-29 12:00:00+00', 'done', '', 'lumi'), "
            "('old2', 'reminder', 'Old 2', '2025-11-30 12:00:00+00', 'done', '', 'lumi'), "
            "('old3', 'reminder', 'Old 3', '2025-12-01 12:00:00+00', 'done', '', 'lumi'), "
            "('year', 'commitment', 'Year', '2026-10-12 12:00:00+00', 'done', '', 'lumi'), "
            "('month1', 'handoff', 'Handoff', '2026-12-05 12:00:00+00', 'done', '', 'lumi'), "
            "('month2', 'work', 'Work', '2026-12-06 22:59:00+00', 'done', '', 'lumi'), "
            "('today', 'decision', '<Finished>', '2026-12-06 23:15:00+00', "
            "'done', 'private note', 'lumi'), "
            "('dropped', 'reminder', 'Dropped', '2026-12-06 23:20:00+00', 'dropped', '', 'lumi'), "
            "('future', 'reminder', 'Future', '2026-12-06 23:45:00+00', 'done', '', 'lumi'), "
            "('undated', 'reminder', 'Undated', NULL, 'done', '', 'lumi'); "
            "INSERT INTO journal.items SELECT 'triage:' || i, 'triage', 'Triage', "
            "'2026-12-06 23:05:00+00', 'done', '', 'lumi' FROM range(300) AS t(i); "
            "INSERT INTO journal.items SELECT kind, kind, kind, '2026-12-04 20:00:00+00', "
            "'done', '', 'lumi' FROM unnest(['mail','crew_health','watch','watch_hit','note','event']) AS t(kind); "
            "INSERT INTO journal.events VALUES ('today', '2026-12-06 23:15:00+00', "
            "'user:alice@example.org', 'close')"
        )

        def result(binding: dict[str, str], period: str, **params: str) -> list[dict[str, Any]]:
            return execute_query(
                connection,
                binding["query"].replace("now()", now),
                {"garden_period": period} | params,
            )

        for period, ids in (
            ("week", ["today"]),
            ("month", ["today", "month2", "month1"]),
            ("year", ["today", "month2", "month1", "year"]),
        ):
            listed = result(table["rows"], period, search="")
            assert [row["id"] for row in listed] == ids
            assert [row["closed_by"] for row in listed] == ["you"] + ["lumi"] * (len(ids) - 1)
            plants = result(garden["data"]["plants"], period)
            if period == "year":
                assert [(row["id"], row["total"]) for row in plants] == [
                    ("2026-10-12", 1),
                    ("2026-11-30", 2),
                    ("2026-12-07", 1),
                ]
                assert [item["title"] for item in plants[1]["items"]] == ["Work", "Handoff"]
            else:
                assert [row["id"] for row in plants] == sorted(ids)
                assert [row["title"] for row in plants if row["bud"]] == ["<Finished>"]
            assert result(summary["items"], period) == [
                {"label": "Bloomed", "value": str(len(ids))},
                {"label": "Best day", "value": "7 Dec · 1"},
                {"label": "Longest streak (days)", "value": "3"},
            ]
        assert [row["id"] for row in result(table["rows"], "year", search="private NOTE")] == [
            "today"
        ]
        assert [row["id"] for row in result(table["rows"], "year", search="12 Oct")] == ["year"]


async def test_czech_dashboard_keeps_the_deník_wording(tmp_path: Path, store: JournalStore) -> None:
    payload = rendered("cs")

    assert payload["title"] == "Deník"
    assert [page["title"] for page in payload["pages"]] == [
        "Pro tebe",
        "Agenti",
        "Historie",
        "Činnost",
        "Kontroly",
        "Zahrada",
    ]
    assert {name: action["label"] for name, action in payload["actions"].items()} == {
        "done": "Hotovo",
        "snooze": "Odložit",
        "drop": "Zahodit",
        "remind": "Nová připomínka",
    }
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(f"ATTACH '{store.path}' AS journal (READ_ONLY)")
    waiting = payload["pages"][0]["blocks"][3]["rows"]["query"]
    rows = connection.execute(waiting, {"search": ""}).fetchall()
    # Labels are rendered, titles stay data as written.
    assert [(row[1], row[2]) for row in rows] == [("Připomínka", "Call the bank")]


async def run_action(
    tmp_path: Path, store: JournalStore, name: str, inputs: dict[str, Any], language: str = "en"
) -> None:
    payload = rendered(language)
    step = payload["actions"][name]["workflow"]["steps"][0]["tool_call"]
    args = WorkflowRenderer().render_native(step["args"], {"inputs": inputs})
    assert args["sources"] == {"j": JOURNAL} and step["allow_side_effects"] is True
    store.sql(args["sql"], args["params"], actor=OWNER_ACTOR, commit=f"journal: {name}")


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    return tmp_path


@pytest.mark.parametrize(("action", "state"), [("done", "done"), ("drop", "dropped")])
async def test_person_closes_any_item_from_the_dashboard(
    workdir: Path, store: JournalStore, action: str, state: str
) -> None:
    await run_action(workdir, store, action, {"id": "wait:1"}, "cs")

    assert store.query(
        "SELECT state, updated_by, closed_at IS NOT NULL AS closed FROM j.items WHERE id = 'wait:1'"
    ) == [{"state": state, "updated_by": OWNER_ACTOR, "closed": True}]
    assert store.query(
        "SELECT actor, action FROM j.events WHERE item_id = 'wait:1' ORDER BY ts DESC LIMIT 1"
    ) == [{"actor": OWNER_ACTOR, "action": "close" if action == "done" else "drop"}]


async def test_closing_a_closed_item_writes_nothing(workdir: Path, store: JournalStore) -> None:
    await run_action(workdir, store, "done", {"id": "wait:1"})
    head = store.head

    await run_action(workdir, store, "done", {"id": "wait:1"})

    assert store.head == head


async def test_snooze_moves_next_at(workdir: Path, store: JournalStore) -> None:
    await run_action(workdir, store, "snooze", {"id": "rem:1", "days": 2}, "cs")

    assert store.query(
        "SELECT next_at > now() + INTERVAL 47 HOUR AS later, updated_by FROM j.items "
        "WHERE id = 'rem:1'"
    ) == [{"later": True, "updated_by": OWNER_ACTOR}]


@pytest.mark.parametrize(
    ("language", "message"),
    [("en", "Say when to remind you"), ("cs", "Vyplň, kdy ti to mám připomenout")],
)
async def test_reminder_is_added_once_and_needs_a_time(
    workdir: Path, store: JournalStore, language: str, message: str
) -> None:
    inputs = {"title": "Buy flowers", "when": "2030-05-01T17:00:00+02:00", "note": None}

    await run_action(workdir, store, "remind", inputs, language)
    head = store.head
    await run_action(workdir, store, "remind", inputs, language)

    assert store.head == head
    assert store.query(
        "SELECT kind, agent_id, owner, created_by, urgency FROM j.items WHERE title = 'Buy flowers'"
    ) == [
        {
            "kind": "reminder",
            "agent_id": "riker",
            "owner": OWNER_ACTOR,
            "created_by": OWNER_ACTOR,
            "urgency": "immediate",
        }
    ]
    with pytest.raises(SQLFailure, match=message):
        await run_action(
            workdir, store, "remind", {"title": "Later", "when": "", "note": None}, language
        )
