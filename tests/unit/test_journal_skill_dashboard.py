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
    template = skill_text("dashboard/dashboard.rich.json") + skill_text(
        "dashboard/exported-actions.json"
    )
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

    cursor = connection.execute(query, {"period": "month"})
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    assert [
        {key: row[key] for key in ("agent", "runs", "idle_pct", "dropped", "duplicates", "snoozes")}
        for row in rows
    ] == [{"agent": "lumi", "runs": 4, "idle_pct": 50, "dropped": 1, "duplicates": 1, "snoozes": 1}]


PARAMS = {"search": "", "agent": ["riker"], "period": "week", "garden_hide": ["weeds", "decision"]}


def run(connection: Any, query: str, **params: Any) -> list[dict[str, Any]]:
    """Run a template query with the params it names (the others are not bound)."""
    wanted = {name: value for name, value in (PARAMS | params).items() if f"${name}" in query}
    return execute_query(connection, query, wanted)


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
    assert payload["params"]["period"]["default"] == "day"
    for query in found:
        for period in ("day", "week", "month", "year"):
            for agent, hide in ((["riker"], ["weeds"]), ([], [])):
                run(connection, query, period=period, agent=agent, garden_hide=hide)
    assert len(found) >= 20


def block_of(payload: dict[str, Any], page: str, title: str) -> dict[str, Any]:
    blocks = next(item for item in payload["pages"] if item["id"] == page)["blocks"]
    return next(block for block in blocks if block.get("title") == title)


def test_pro_tebe_is_one_expandable_list_per_kind_in_the_order_that_needs_you_most() -> None:
    payload = rendered("en")
    tables = [block for block in payload["pages"][0]["blocks"] if block["type"] == "data_table"]
    # The page's quick capture leads, above the first list, on an untitled list of what you just added.
    added, lists = tables[0], tables[1:]
    assert "title" not in added and not added.get("hide_when_empty") and "empty" not in added
    assert added["item"]["capture"] == {
        "run": "capture",
        "text_input": "title",
        "when_input": "when",
        "placeholder": "Add… e.g. “Call tomorrow at 9”",
    }

    assert [block["title"] for block in lists] == [
        "Decide",
        "Deadlines",
        "You promised",
        "Reminders",
        "Other",
        "You wait for others",
        "Snoozed",
        "Coming up (14 days)",
    ]
    assert all(block["layout"] == "items" for block in tables)
    assert all(block.get("hide_when_empty") and "capture" not in block["item"] for block in lists)
    # Only waiting for others is shortened; the Agents tab lists it in full.
    assert [block["item"].get("limit") for block in lists] == [None] * 5 + [5, None, None]
    assert [(block["icon"], block["color"]) for block in lists] == [
        ("scale", "violet"),
        ("alert", "rose"),
        ("handshake", "teal"),
        ("bell", "amber"),
        ("info", "gray"),
        ("hourglass", "blue"),
        ("clock", "slate"),
        ("calendar", "sky"),
    ]
    slots = ("done", "snooze", "edit", "decide", "delegate", "drop")
    assert [name for name in slots if name in lists[0]["item"]] == list(slots)
    assert lists[0]["item"]["snooze"]["run"] == "snooze_until"
    # Waiting for someone: settle, snooze, edit or drop, never decide or hand over.
    waiting = lists[5]["item"]
    assert [name for name in slots if name in waiting] == ["done", "snooze", "edit", "drop"]
    assert waiting["done"]["label"] == "Settled"
    assert not [block for block in lists if "row_actions" in block]


def test_a_list_row_is_its_text_with_a_marker_and_the_rest_in_the_expansion() -> None:
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute("CREATE SCHEMA journal")
    connection.execute(
        "CREATE TABLE journal.items (id VARCHAR, kind VARCHAR, title VARCHAR, agent_id VARCHAR, "
        "owner VARCHAR, state VARCHAR, due_at TIMESTAMPTZ, next_at TIMESTAMPTZ, notes VARCHAR, "
        "created_at TIMESTAMPTZ, created_by VARCHAR)"
    )
    # Monday 7 December 2026, 08:00 in Prague.
    now = "TIMESTAMPTZ '2026-12-07 07:00:00+00'"
    connection.execute(
        "CREATE TABLE journal.events (ts TIMESTAMPTZ, item_id VARCHAR, actor VARCHAR, "
        "action VARCHAR, detail VARCHAR)"
    )
    connection.execute(
        "INSERT INTO journal.items VALUES "
        "('late', 'decision', 'Renew the hosting?', 'riker', 'user:a@example.org', 'open', "
        "'2026-12-04 10:00:00+00', NULL, 'Ends 31 December.', '2026-12-01 10:00:00+00', 'riker'), "
        "('soon', 'decision', 'Pick the furniture', 'riker', 'user:a@example.org', 'open', "
        "'2026-12-07 15:00:00+00', NULL, NULL, '2026-12-05 10:00:00+00', 'riker'), "
        "('later', 'decision', 'Pick the lamp', 'riker', 'user:a@example.org', 'open', "
        "'2026-12-20 15:00:00+00', NULL, NULL, '2026-12-06 10:00:00+00', 'user:a@example.org'), "
        "('mine', 'decision', 'Not for you', 'riker', 'agent:riker', 'open', NULL, NULL, NULL, "
        "'2026-12-06 10:00:00+00', 'riker'), "
        "('old', 'waiting_for', 'Quote from the plumber', 'riker', 'ext:Plumber', 'open', NULL, "
        "NULL, NULL, '2026-11-26 10:00:00+00', 'riker'), "
        "('new', 'waiting_for', 'Parcel', 'riker', 'ext:Shop', 'open', NULL, NULL, NULL, "
        "'2026-12-06 10:00:00+00', 'riker'), "
        "('done', 'decision', 'Closed', 'riker', 'user:a@example.org', 'done', NULL, NULL, NULL, "
        "'2026-12-01 10:00:00+00', 'riker')"
    )
    connection.execute("ALTER TABLE journal.items ADD COLUMN data JSON")
    connection.execute("ALTER TABLE journal.items ADD COLUMN source VARCHAR DEFAULT 'chat'")
    connection.execute(
        "ALTER TABLE journal.items ADD COLUMN updated_at TIMESTAMPTZ "
        "DEFAULT TIMESTAMPTZ '2026-12-02 09:00:00+00'"
    )
    connection.execute(
        """UPDATE journal.items SET data = '{"options": ["Renew", "Move"]}' WHERE id = 'late'"""
    )
    connection.execute(
        "INSERT INTO journal.events VALUES ('2026-12-01 10:00:00+00', 'late', 'riker', 'add', "
        "'Renew the hosting?'), ('2026-12-02 09:00:00+00', 'late', 'user:a@example.org', "
        "'update', 'edited')"
    )
    payload = rendered("en")

    def rows(page: int, title: str) -> list[dict[str, Any]]:
        query = block_of(payload, ["overview", "agents"][page], title)["rows"]["query"]
        return run(connection, query.replace("now()", now), agent=[])

    decide = rows(0, "Decide")
    # Overdue first, then due today, then the rest; the agent's own item is not here.
    assert [(row["id"], row["marker"], row["tone"]) for row in decide] == [
        ("late", "overdue 3 d", "critical"),
        ("soon", "today", "warning"),
        ("later", "", ""),
    ]
    assert decide[0] | {"id": None} == {
        "id": None,
        "text": "Renew the hosting?",
        "marker": "overdue 3 d",
        "tone": "critical",
        "kind_label": "Decide",
        "kind_icon": "scale",
        "kind_hue": "violet",
        "who": "",
        "due": "4 Dec",
        "remind": "",
        "by": "riker",
        "since": "1 Dec · 6 d",
        "notes": "Ends 31 December.",
        "item_kind": "decision",
        # Its last write, 2 Dec 09:00 UTC, in microseconds: what an edit opened now is based on.
        "version": "1796202000000000",
        "due_iso": "2026-12-04T10:00:00Z",
        "note": "Ends 31 December.",
        "options": '["Renew","Move"]',
        "can_decide": True,
        "can_delegate": False,
        "source_label": "Chat",
        "history": json.dumps(
            [
                {"at": "2026-12-02T09:00:00Z", "actor": "you", "text": "updated: edited"},
                {"at": "2026-12-01T10:00:00Z", "actor": "riker", "text": "added"},
            ],
            separators=(",", ":"),
        ),
    }
    # Without options or events the decision offers only a free answer and no history.
    assert decide[2]["options"] == "[]" and decide[2]["history"] is None
    # An unset value is empty text, never a dash.
    assert decide[2]["by"] == "you" and decide[2]["due"] == "20 Dec" and decide[2]["notes"] == ""
    waiting = rows(0, "You wait for others")
    assert [(row["id"], row["who"], row["marker"]) for row in waiting] == [
        ("old", "Plumber", "waiting 11 d"),
        ("new", "Shop", ""),
    ]
    assert waiting[0]["kind_icon"] == "hourglass" and waiting[0]["kind_hue"] == "blue"

    # Snoozing a follow-up moves it from waiting for others to Snoozed, like your own items.
    connection.execute(
        "UPDATE journal.items SET state = 'snoozed', next_at = '2026-12-09 08:00:00+00' "
        "WHERE id IN ('new', 'soon')"
    )
    assert [row["id"] for row in rows(0, "You wait for others")] == ["old"]
    assert sorted(row["id"] for row in rows(0, "Snoozed")) == ["new", "soon"]


def test_the_agent_filter_narrows_a_list_to_its_agents_items() -> None:
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute("CREATE SCHEMA journal")
    connection.execute(
        "CREATE TABLE journal.items (id VARCHAR, kind VARCHAR, title VARCHAR, agent_id VARCHAR, "
        "owner VARCHAR, state VARCHAR, due_at TIMESTAMPTZ, next_at TIMESTAMPTZ, notes VARCHAR, "
        "created_at TIMESTAMPTZ, created_by VARCHAR)"
    )
    connection.execute(
        "INSERT INTO journal.items VALUES "
        "('a', 'commitment', 'Mine', 'riker', 'user:a@example.org', 'open', NULL, NULL, NULL, now(), 'riker'), "
        "('b', 'commitment', 'Theirs', 'lumi', 'user:a@example.org', 'open', NULL, NULL, NULL, now(), 'lumi')"
    )
    connection.execute("ALTER TABLE journal.items ADD COLUMN data JSON")
    connection.execute("ALTER TABLE journal.items ADD COLUMN source VARCHAR")
    connection.execute("ALTER TABLE journal.items ADD COLUMN updated_at TIMESTAMPTZ")
    connection.execute(
        "CREATE TABLE journal.events (ts TIMESTAMPTZ, item_id VARCHAR, actor VARCHAR, "
        "action VARCHAR, detail VARCHAR)"
    )
    query = block_of(rendered("en"), "overview", "You promised")["rows"]["query"]

    assert [row["id"] for row in run(connection, query, agent=["lumi"])] == ["b"]
    assert [row["id"] for row in run(connection, query, agent=[])] == ["a", "b"]
    assert [row["id"] for row in run(connection, query, agent=["riker"], search="theirs")] == []


def garden_connection() -> tuple[Any, str]:
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute("CREATE SCHEMA journal")
    connection.execute(
        "CREATE TABLE journal.items (id VARCHAR, kind VARCHAR, title VARCHAR, agent_id VARCHAR, "
        "state VARCHAR, due_at TIMESTAMPTZ, notes VARCHAR, created_at TIMESTAMPTZ, "
        "created_by VARCHAR, updated_by VARCHAR, closed_at TIMESTAMPTZ)"
    )
    connection.execute(
        "CREATE TABLE journal.events (item_id VARCHAR, ts TIMESTAMPTZ, actor VARCHAR, action VARCHAR, "
        "detail VARCHAR)"
    )
    # Monday 7 December 2026, 00:30 in Prague: local midnight is just behind us.
    now = "TIMESTAMPTZ '2026-12-06 23:30:00+00'"
    done = [
        # id, kind, closed (UTC)
        ("today", "decision", "2026-12-06 23:15:00+00"),
        ("yesterday", "reminder", "2026-12-06 12:00:00+00"),
        ("five", "handoff", "2026-12-02 12:00:00+00"),
        ("twenty", "work", "2026-11-17 12:00:00+00"),
        ("halfyear", "commitment", "2026-06-12 12:00:00+00"),
        ("ancient", "reminder", "2025-11-01 12:00:00+00"),
        ("future", "reminder", "2026-12-06 23:45:00+00"),
        ("triage", "triage", "2026-12-06 23:05:00+00"),
        ("mail", "mail", "2026-12-06 23:05:00+00"),
    ]
    values = [
        f"('{i}', '{kind}', 'Done {i}', 'riker', 'done', NULL, NULL, '2026-01-01 10:00:00+00', "
        f"'riker', 'lumi', '{closed}')"
        for i, kind, closed in done
    ]
    open_items = [
        # id, kind, state, due (UTC), created (UTC)
        ("overdue", "deadline", "open", "2026-12-04 10:00:00+00", "2026-12-06 10:00:00+00"),
        ("dried", "commitment", "open", None, "2026-11-20 10:00:00+00"),
        ("overgrown", "waiting_for", "delivered", None, "2026-11-28 10:00:00+00"),
        ("growing", "prep", "prepared", None, "2026-12-02 10:00:00+00"),
        ("fresh", "decision", "snoozed", None, "2026-12-06 10:00:00+00"),
        ("event", "event", "open", None, "2026-12-06 10:00:00+00"),
    ]
    values += [
        f"('{i}', '{kind}', 'Open {i}', 'riker', '{state}', "
        f"{'NULL' if due is None else repr(due)}, 'note', '{created}', 'lumi', 'lumi', NULL)"
        for i, kind, state, due, created in open_items
    ]
    values.append(
        "('dropped', 'decision', 'Dropped', 'riker', 'dropped', NULL, NULL, "
        "'2026-12-01 10:00:00+00', 'lumi', 'lumi', '2026-12-05 10:00:00+00')"
    )
    connection.execute("INSERT INTO journal.items VALUES " + ", ".join(values))
    connection.execute(
        "INSERT INTO journal.events VALUES ('today', '2026-12-06 23:15:00+00', 'user:a@example.org', 'close', NULL)"
    )
    for column in (
        "next_at TIMESTAMPTZ",
        "owner VARCHAR",
        "data JSON",
        "source VARCHAR",
        "updated_at TIMESTAMPTZ",
    ):
        connection.execute(f"ALTER TABLE journal.items ADD COLUMN {column}")
    return connection, now


GARDEN_ORDER = ["today", "yesterday", "five", "twenty", "halfyear"]


def test_the_garden_shows_what_finished_as_flowers_and_what_is_open_as_weeds() -> None:
    page = rendered("en")
    garden = block_of(page, "garden", "Garden")
    connection, now = garden_connection()

    def plants(**params: Any) -> list[dict[str, Any]]:
        query = garden["data"]["plants"]["query"].replace("now()", now)
        return run(connection, query, **params)

    for period, flowers in (
        ("day", ["today"]),
        ("week", ["today", "yesterday", "five"]),
        ("month", ["today", "yesterday", "five", "twenty"]),
        ("year", GARDEN_ORDER),
    ):
        rows = plants(period=period, garden_hide=[], agent=[])
        assert sorted(r["id"] for r in rows if r["type"] == "flower") == sorted(flowers), period
        # Weeds show whatever the period is: only the period narrows the flowers.
        assert sorted(r["id"] for r in rows if r["type"] == "weed") == [
            "dried",
            "fresh",
            "growing",
            "overdue",
            "overgrown",
        ], period
    rows = plants(period="day", garden_hide=[], agent=[])
    # Work and handoff are commitments; triage, mail and events are not in the garden.
    kinds = {r["id"]: r["gkind"] for r in plants(period="year", garden_hide=[], agent=[])}
    assert [kinds[i] for i in ("five", "twenty", "today")] == [
        "commitment",
        "commitment",
        "decision",
    ]
    assert not {"triage", "mail", "event", "dropped", "ancient", "future"} & set(kinds)
    assert {r["id"]: (r["age"], r["over"]) for r in rows if r["type"] == "weed"} == {
        "overdue": (1, 3),
        "dried": (17, None),
        "overgrown": (9, None),
        "growing": (5, None),
        "fresh": (1, None),
    }
    # A finished day is the local one: 00:15 on the 7th in Prague.
    assert [r["day"] for r in rows if r["id"] == "today"] == ["2026-12-07"]


def test_the_legend_hides_kinds_stages_and_groups_in_the_lists_and_metrics() -> None:
    page = rendered("en")
    connection, now = garden_connection()

    def listed(title: str, **params: Any) -> list[str]:
        query = block_of(page, "garden", title)["rows"]["query"].replace("now()", now)
        return [row["id"] for row in run(connection, query, agent=[], **params)]

    def metric(index: int, **params: Any) -> int:
        grid = next(block for block in page["pages"][5]["blocks"] if block["type"] == "grid")
        query = grid["blocks"][index]["value"]["query"].replace("now()", now)
        return run(connection, query, agent=[], **params)[0]["value"]

    assert listed("Weeds, worst first", period="day", garden_hide=[]) == [
        "overdue",
        "dried",
        "overgrown",
        "growing",
        "fresh",
    ]
    assert listed("Weeds, worst first", period="day", garden_hide=["dried", "decision"]) == [
        "overdue",
        "overgrown",
        "growing",
    ]
    assert listed("Weeds, worst first", period="day", garden_hide=["weeds"]) == []
    assert listed("What bloomed", period="week", garden_hide=[]) == ["today", "yesterday", "five"]
    assert listed("What bloomed", period="week", garden_hide=["decision", "commitment"]) == [
        "yesterday"
    ]
    assert listed("What bloomed", period="week", garden_hide=["flowers"]) == []
    assert (
        metric(0, period="week", garden_hide=[]),
        metric(0, period="week", garden_hide=["decision"]),
    ) == (3, 2)
    assert (metric(1, garden_hide=[]), metric(1, garden_hide=["weeds"])) == (5, 0)
    # The streak counts days with a finished item: 7 Dec, 6 Dec, 2 Dec.
    assert metric(2, garden_hide=[]) == 2


# What the synthetic garden holds in the week of 7 December, by hand: flowers are today's decision,
# yesterday's reminder and the commitment (a handoff) of five days ago; weeds are one open item of each
# stage. A legend row counts what turning it on would add, given every other choice.
KINDS_IN_WEEK = {
    "decision": 2,
    "deadline": 1,
    "commitment": 2,
    "reminder": 1,
    "waiting_for": 1,
    "prep": 1,
}
STAGES_IN_WEEK = {"fresh": 1, "growing": 1, "overgrown": 1, "dried": 1, "overdue": 1}


@pytest.mark.parametrize(
    ("hide", "flowers", "weeds", "legend"),
    [
        (
            [],
            3,
            5,
            {"master": {"flowers": 3, "weeds": 5}, "kind": KINDS_IN_WEEK, "stage": STAGES_IN_WEEK},
        ),
        (
            ["decision"],
            2,
            4,
            {
                "master": {"flowers": 2, "weeds": 4},
                "kind": KINDS_IN_WEEK,
                "stage": {**STAGES_IN_WEEK, "fresh": 0},
            },
        ),
        (
            ["weeds"],
            3,
            0,
            {
                "master": {"flowers": 3, "weeds": 5},
                "kind": {
                    "decision": 1,
                    "deadline": 0,
                    "commitment": 1,
                    "reminder": 1,
                    "waiting_for": 0,
                    "prep": 0,
                },
                # With weeds off, no stage would add anything.
                "stage": {stage: 0 for stage in STAGES_IN_WEEK},
            },
        ),
        (
            ["dried", "overdue", "flowers"],
            0,
            3,
            {
                "master": {"flowers": 3, "weeds": 3},
                "kind": {
                    "decision": 1,
                    "deadline": 0,
                    "commitment": 0,
                    "reminder": 0,
                    "waiting_for": 1,
                    "prep": 1,
                },
                "stage": STAGES_IN_WEEK,
            },
        ),
    ],
)
def test_every_garden_number_comes_from_one_set_and_reconciles(
    hide: list[str], flowers: int, weeds: int, legend: dict[str, dict[str, int]]
) -> None:
    page = rendered("en")
    connection, now = garden_connection()
    params = {"period": "week", "garden_hide": hide, "agent": []}

    def query(block: dict[str, Any]) -> str:
        return block["query"].replace("now()", now)

    garden = block_of(page, "garden", "Garden")
    plants = run(connection, query(garden["data"]["plants"]), **params)
    grid = next(block for block in page["pages"][5]["blocks"] if block["type"] == "grid")
    metrics = [run(connection, query(m["value"]), **params)[0]["value"] for m in grid["blocks"][:2]]
    weed_list = run(
        connection,
        block_of(page, "garden", "Weeds, worst first")["rows"]["query"].replace("now()", now),
        **params,
    )
    flower_list = run(
        connection,
        block_of(page, "garden", "What bloomed")["rows"]["query"].replace("now()", now),
        **params,
    )
    counted: dict[str, dict[str, int]] = {}
    for row in run(connection, query(garden["data"]["legend"]), **params):
        counted.setdefault(row["grp"], {})[row["key"]] = row["n"]

    # The scene, the metric cards and the two lists show the same flowers and the same weeds.
    assert (len(weed_list), metrics[1]) == (weeds, weeds)
    assert (len(flower_list), metrics[0]) == (flowers, flowers)
    assert [r["type"] for r in plants].count("flower") == flowers
    assert [r["type"] for r in plants].count("weed") == weeds
    # And the legend is the same set, counted for what each row would add.
    assert counted == legend
    # With nothing switched off the legend adds up to the scene: kinds to every plant, stages to the weeds.
    if not hide:
        assert sum(counted["kind"].values()) == len(plants)
        assert sum(counted["stage"].values()) == weeds


def test_the_period_chips_are_today_seven_days_thirty_days_and_a_year() -> None:
    options = rendered("cs")["params"]["period"]["options"]["query"]

    assert "'day', 'Dnes'" in options and "'week', '7 dní'" in options
    assert "'month', '30 dní'" in options and "'year', 'Rok'" in options
    assert [
        block["param"]
        for block in rendered("cs")["pages"][2]["blocks"]
        if block["type"] == "select"
    ] == ["period"]
    assert [
        block["param"]
        for block in rendered("cs")["pages"][3]["blocks"]
        if block["type"] == "select"
    ] == ["period"]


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
        "reopen": "Znovu otevřít",
        "snooze": "Odložit",
        "snooze_until": "Odložit",
        "unsnooze": "Zrušit odložení",
        "drop": "Zahodit",
        "undrop": "Vrátit zahozené",
        "edit": "Upravit",
        "decide": "Rozhodnout",
        "delegate": "Předat agentovi",
        "capture": "Přidat",
        "remind": "Nová připomínka",
    }
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(f"ATTACH '{store.path}' AS journal (READ_ONLY)")
    reminders = block_of(payload, "overview", "Připomínky")["rows"]["query"]
    rows = run(connection, reminders, agent=[])
    # Labels are rendered, titles stay data as written; the Czech marker and kind are words.
    assert [(row["kind_label"], row["text"], row["marker"]) for row in rows] == [
        ("Připomínka", "Call the bank", "dnes")
    ]
    assert block_of(payload, "overview", "Čekáš na ostatní")["icon"] == "hourglass"


async def run_action(
    tmp_path: Path, store: JournalStore, name: str, inputs: dict[str, Any], language: str = "en"
) -> dict[str, Any] | None:
    payload = rendered(language)
    step = payload["actions"][name]["workflow"]["steps"][0]["tool_call"]
    args = WorkflowRenderer().render_native(step["args"], {"inputs": inputs})
    assert args["sources"] == {"j": JOURNAL} and step["allow_side_effects"] is True
    result = store.sql(args["sql"], args["params"], actor=OWNER_ACTOR, commit=f"journal: {name}")
    # What the undo of this run would submit to the inverse action.
    context = {"inputs": inputs, "result": {"value": result}}
    return WorkflowRenderer().render_native(step.get("outputs", {}), context).get("undo")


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


def item(store: JournalStore, item_id: str) -> dict[str, Any]:
    return store.query(
        "SELECT state, owner, CAST(next_at AS VARCHAR) AS next_at, closed_at IS NOT NULL AS closed, "
        # An undo leaves no trace in data: an emptied object reads as no data.
        "nullif(CAST(data AS VARCHAR), '{}') AS data FROM j.items WHERE id = $id",
        {"id": item_id},
    )[0]


def last_event(store: JournalStore, item_id: str) -> str:
    return store.query(
        "SELECT action FROM j.events WHERE item_id = $id ORDER BY ts DESC LIMIT 1", {"id": item_id}
    )[0]["action"]


@pytest.mark.parametrize(("action", "inverse"), [("done", "reopen"), ("drop", "undrop")])
async def test_undo_of_closing_restores_the_previous_state_once(
    workdir: Path, store: JournalStore, action: str, inverse: str
) -> None:
    before = item(store, "wait:1")

    undo = await run_action(workdir, store, action, {"id": "wait:1"})
    assert item(store, "wait:1")["closed"] is True
    await run_action(workdir, store, inverse, undo)

    assert item(store, "wait:1") == before
    assert last_event(store, "wait:1") == inverse
    # The inverse acts only on the state it undoes: on an open item it writes nothing.
    head = store.head
    with pytest.raises(SQLFailure, match="can no longer be undone"):
        await run_action(workdir, store, inverse, undo)
    assert store.head == head
    # Closing what is already closed changes nothing, so there is nothing to undo.
    await run_action(workdir, store, action, {"id": "wait:1"})
    assert await run_action(workdir, store, action, {"id": "wait:1"}) == {}


def opened(store: JournalStore, item_id: str) -> dict[str, str]:
    """The edit inputs of a form opened now: the item's id and the time of its last write."""
    [row] = store.query(
        "SELECT CAST(epoch_us(updated_at) AS VARCHAR) AS at FROM j.items WHERE id = $id",
        {"id": item_id},
    )
    return {"id": item_id, "at": row["at"]}


def events(store: JournalStore, item_id: str) -> list[dict[str, Any]]:
    return store.query(
        "SELECT CAST(ts AS VARCHAR) AS ts, actor, action, detail FROM j.events "
        "WHERE item_id = $id ORDER BY ts",
        {"id": item_id},
    )


@pytest.mark.parametrize(
    ("forward", "inverse", "since"),
    [
        # Closed in one document, reopened and closed again in another.
        ("done", "reopen", [("reopen", None), ("done", {})]),
        ("drop", "undrop", [("undrop", None), ("drop", {})]),
        # Snoozed in one document, its note edited from the other one's Snoozed list.
        (
            "snooze_until",
            "unsnooze",
            [("edit", {"title": "Wait for the invoice", "notes": "Call Friday"})],
        ),
    ],
)
async def test_a_stale_undo_leaves_a_later_change_alone(
    workdir: Path,
    store: JournalStore,
    forward: str,
    inverse: str,
    since: list[tuple[str, dict[str, Any] | None]],
) -> None:
    first = {"id": "wait:1", "until": "2030-01-01T08:00:00.000Z"}
    stale = await run_action(workdir, store, forward, first)
    for name, extra in since:
        # Another document's own undo inputs, or the plain inputs of a later write.
        inputs = stale if extra is None else {**first, **opened(store, "wait:1"), **extra}
        await run_action(workdir, store, name, inputs)
    after, log, head = item(store, "wait:1"), events(store, "wait:1"), store.head

    with pytest.raises(SQLFailure, match="can no longer be undone"):
        await run_action(workdir, store, inverse, stale)

    assert (item(store, "wait:1"), events(store, "wait:1"), store.head) == (after, log, head)


async def test_unsnooze_puts_back_state_and_time_only_while_that_snooze_holds(
    workdir: Path, store: JournalStore
) -> None:
    before = item(store, "rem:1")
    first = {"id": "rem:1", "until": "2030-01-01T08:00:00.000Z"}

    undo = await run_action(workdir, store, "snooze_until", first)
    assert undo is not None and {k: v for k, v in undo.items() if k != "at"} == first
    snoozed = item(store, "rem:1")
    assert (snoozed["state"], snoozed["next_at"]) == ("snoozed", "2030-01-01 08:00:00+00")
    await run_action(workdir, store, "unsnooze", undo)
    assert item(store, "rem:1") == before
    assert last_event(store, "rem:1") == "unsnooze"

    # Snoozed again since: the older undo no longer matches and writes nothing.
    older = await run_action(workdir, store, "snooze_until", first)
    await run_action(workdir, store, "snooze_until", {**first, "until": "2030-02-01T08:00:00Z"})
    head = store.head
    with pytest.raises(SQLFailure, match="can no longer be undone"):
        await run_action(workdir, store, "unsnooze", older)
    assert store.head == head


async def test_snooze_needs_a_future_time(workdir: Path, store: JournalStore) -> None:
    with pytest.raises(SQLFailure, match="Pick a time in the future"):
        await run_action(
            workdir, store, "snooze_until", {"id": "rem:1", "until": "2020-01-01T08:00:00Z"}
        )


async def test_edit_changes_title_and_notes(workdir: Path, store: JournalStore) -> None:
    await run_action(
        workdir,
        store,
        "edit",
        {**opened(store, "rem:1"), "title": "Call the bank at 9", "notes": "Ask about fees"},
    )

    assert store.query("SELECT title, notes FROM j.items WHERE id = 'rem:1'") == [
        {"title": "Call the bank at 9", "notes": "Ask about fees"}
    ]
    assert last_event(store, "rem:1") == "update"


async def test_an_edit_opened_before_a_later_change_does_not_overwrite_it(
    workdir: Path, store: JournalStore
) -> None:
    # Opened in My Day, then the note changes in the Journal, then My Day saves a title change.
    stale = {**opened(store, "rem:1"), "title": "Call the bank", "notes": ""}
    await run_action(
        workdir,
        store,
        "edit",
        {**opened(store, "rem:1"), "title": "Call the bank", "notes": "Ask about fees"},
    )
    after, log, head = item(store, "rem:1"), events(store, "rem:1"), store.head

    with pytest.raises(SQLFailure, match="changed since"):
        await run_action(workdir, store, "edit", {**stale, "title": "Call the bank at 9"})

    assert (item(store, "rem:1"), events(store, "rem:1"), store.head) == (after, log, head)

    # A year later the collector removed its history; the item stays editable.
    store.sql("DELETE FROM j.events WHERE item_id = 'rem:1'", {}, actor=OWNER_ACTOR, commit="prune")
    fresh = {**opened(store, "rem:1"), "title": "Call the bank at 9", "notes": "Ask about fees"}
    await run_action(workdir, store, "edit", fresh)
    assert store.query("SELECT title FROM j.items WHERE id = 'rem:1'") == [
        {"title": "Call the bank at 9"}
    ]


async def test_a_note_longer_than_the_form_holds_is_refused_not_dropped(
    workdir: Path, store: JournalStore
) -> None:
    edit = {**opened(store, "rem:1"), "title": "Call the bank"}
    with pytest.raises(SQLFailure, match="at most 2,000 characters"):
        await run_action(workdir, store, "edit", {**edit, "notes": "x" * 2001})

    # An agent wrote a longer note: the form shows it cut, and only that cut text keeps it.
    long = "y" * 2500
    store.sql(
        [
            "UPDATE j.items SET notes = $n, updated_at = now(), updated_by = current_actor() "
            "WHERE id = 'rem:1'",
            "INSERT INTO j.events SELECT now(), id, current_actor(), 'update', NULL "
            "FROM j.items WHERE id = 'rem:1'",
        ],
        {"n": long},
        actor=OWNER_ACTOR,
        commit="journal: note",
    )
    edit = {**opened(store, "rem:1"), "title": "Call the bank"}
    await run_action(
        workdir, store, "edit", {**edit, "title": "Call the bank at 9", "notes": long[:2000] + "…"}
    )
    assert store.query("SELECT title, notes FROM j.items WHERE id = 'rem:1'") == [
        {"title": "Call the bank at 9", "notes": long}
    ]
    edit = {**opened(store, "rem:1"), "title": "Call the bank at 9"}
    with pytest.raises(SQLFailure, match="at most 2,000 characters"):
        await run_action(workdir, store, "edit", {**edit, "notes": "short correction"})
    assert store.query("SELECT notes FROM j.items WHERE id = 'rem:1'") == [{"notes": long}]


async def test_decide_records_the_choice_for_the_handler_once(
    workdir: Path, store: JournalStore
) -> None:
    store.sql(
        [
            "INSERT INTO j.items SELECT 'dec:1', 'decision', 'Renew the hosting?', 'riker', "
            f"'{OWNER_ACTOR}', 'chat', 'conv_' || repeat('a', 32), NULL, 'open', 'digest', NULL, "
            """NULL, NULL, '{"options": ["Renew", "Move"]}', NULL, now(), current_actor(), now(), """
            "current_actor(), NULL",
            "INSERT INTO j.events SELECT now(), 'dec:1', current_actor(), 'add', NULL",
        ],
        actor="riker",
        commit="seed",
    )

    await run_action(workdir, store, "decide", {"id": "dec:1", "choice": "Move"})

    decided = item(store, "dec:1")
    assert decided["owner"] == "agent:riker" and decided["state"] == "open"
    assert json.loads(decided["data"])["choice"] == {"id": "Move", "label": "Move"}
    assert store.query(
        "SELECT action, detail FROM j.events WHERE item_id = 'dec:1' ORDER BY ts DESC LIMIT 1"
    ) == [{"action": "decided", "detail": "Move"}]
    with pytest.raises(SQLFailure, match="already closed or decided"):
        await run_action(workdir, store, "decide", {"id": "dec:1", "choice": "Renew"})


async def test_delegate_hands_a_personal_item_to_its_handler(
    workdir: Path, store: JournalStore
) -> None:
    await run_action(workdir, store, "delegate", {"id": "rem:1"})

    assert item(store, "rem:1")["owner"] == "agent:riker"
    assert last_event(store, "rem:1") == "delegate"
    # Someone else's item is not the person's to hand over.
    head = store.head
    await run_action(workdir, store, "delegate", {"id": "wait:1"})
    assert store.head == head


async def test_capture_adds_a_promise_or_a_timed_reminder(
    workdir: Path, store: JournalStore
) -> None:
    await run_action(workdir, store, "capture", {"title": "Book the dentist", "when": None})
    await run_action(
        workdir, store, "capture", {"title": "Call Alice", "when": "2030-05-01T09:00:00+02:00"}
    )

    assert store.query(
        "SELECT title, kind, owner, CAST(next_at AS VARCHAR) AS next_at FROM j.items "
        "WHERE source = 'dashboard' ORDER BY title"
    ) == [
        {"title": "Book the dentist", "kind": "commitment", "owner": OWNER_ACTOR, "next_at": None},
        {
            "title": "Call Alice",
            "kind": "reminder",
            "owner": OWNER_ACTOR,
            "next_at": "2030-05-01 07:00:00+00",
        },
    ]


def test_exported_actions_are_the_dashboard_actions() -> None:
    dashboard = json.loads(
        skill_text("dashboard/dashboard.rich.json").replace("${journal}", "${source}")
    )["actions"]
    exported = json.loads(skill_text("dashboard/exported-actions.json"))

    shared = set(dashboard) & set(exported)
    assert shared == {
        "done", "reopen", "snooze_until", "unsnooze", "drop", "undrop", "edit", "decide",
        "delegate", "capture",
    }  # fmt: skip
    assert {name: exported[name] for name in shared} == {name: dashboard[name] for name in shared}
    # Every exported undo names an exported inverse.
    assert all(
        action["undo"]["run"] in exported for action in exported.values() if "undo" in action
    )
