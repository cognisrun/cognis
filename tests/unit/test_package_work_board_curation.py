"""A real-shaped Work board updates from 0.2.2 and its first curated sweep focuses it.

The 0.2.2 board shows 69 items as needing the person: long-running critical alerts,
assigned and stale issues, old conflicted changes, own changes nobody was asked to
review, review requests of every shape and direct asks. After the update one full
sweep (with source times) and one curation by a stubbed board agent leave at most 15
items for the person, each with a reason and a next step, in the curated order.
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pypdf import PdfReader

from cognis.api.package_models import PackagePlanRequest
from cognis.channels.rich_markdown import render_rich_markdown
from cognis.core.deliverable_preview import prepare_deliverable_html
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.core.rich_data import (
    DOCUMENT_EVALUATION_TIMEOUT_SECONDS,
    data_service,
    evaluated_payload,
)
from cognis.rendering.deliverables import render_pdf_bytes
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import (
    BOARD,
    REFRESH,
    agent,
    board_blocks,
    refreshing,
    set_up,
    sql,
)
from tests.unit.test_package_work_board_update import (  # noqa: F401 - fixture
    bundled_release,
    read_all,
    real_shaped_config,
)
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).resolve().parents[2] / "cognis/system_skills/work-board"
ME = "person"
SOURCES = ["tracker", "mail", "ops", "notes"]
NOW = datetime.now(UTC)


def ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


def working_days_ago(n: int) -> str:
    """A time n working days back, so the chase rule does not depend on today's weekday."""
    day = NOW
    while n:
        day -= timedelta(days=1)
        if day.isoweekday() < 6:
            n -= 1
    return day.isoformat()


TITLES = {
    "alert": [
        "Error budget burn on the checkout API",
        "Disk almost full on a build runner",
        "Certificate expires soon on the status page",
        "Queue backlog above threshold",
    ],
    "issue": [
        "Retry loop in the import worker",
        "Search ignores accented names",
        "Export times out for large projects",
        "Flaky login test on CI",
        "Document the new settings page",
        "Rate limit headers missing",
    ],
    "pr": [
        "Cache the parsed config",
        "Move billing jobs to the new queue",
        "Drop the legacy export path",
        "Add tracing to the sync service",
    ],
    "review_request": [
        "Rewrite the session store",
        "Bump the database driver",
        "Split the settings form",
        "Paginate the audit log",
    ],
    "ask": [
        "Can you approve the release notes?",
        "Which date works for the migration?",
        "Could you look at the failing deploy?",
        "Is the new pricing page ready?",
    ],
}


def ledger_rows() -> list[dict[str, Any]]:
    """69 items in the shapes a real engineering board holds, with the 0.2.3 sweep's view.

    `status` is what 0.2.2 collected, `now` what the 0.2.3 collector reports with the
    finer vocabulary; `activity` is the source's last activity.
    """
    rows: list[dict[str, Any]] = []

    def add(key: str, kind: str, status: str, **extra: Any) -> None:
        source = extra.pop("source", "tracker")
        rows.append(
            {
                "key": key,
                "source": source,
                "kind": kind,
                "status": status,
                "now": extra.pop("now", status),
                "title": TITLES[kind][
                    len([r for r in rows if r["kind"] == kind]) % len(TITLES[kind])
                ],
                "owner": extra.pop("owner", None),
                "waiting_on": extra.pop("waiting_on", None),
                "activity": extra.pop("activity", ago(1)),
                "actor": extra.pop("actor", "someone"),
                "attrs": extra.pop("attrs", None),
            }
        )

    for n in range(13):
        add(
            f"ops:alert{n}",
            "alert",
            "firing_critical",
            source="ops",
            activity=ago(10 + 3 * n),
            attrs={"started_at": ago(10 + 3 * n)},
        )
    for n in range(16):
        add(f"tracker:svc#{100 + n}", "issue", "assigned_me", owner=ME, activity=ago(3 + n))
    for n in range(11):
        add(f"tracker:svc#{200 + n}", "issue", "stale", owner=ME, activity=ago(60 + 10 * n))
    for n in range(8):
        add(f"tracker:app#{300 + n}", "pr", "dirty_conflict", owner=ME, activity=ago(40 + 10 * n))
    # Own changes nobody was asked to review: three moved yesterday, two idle for a week.
    for n in range(5):
        add(
            f"tracker:app#{400 + n}",
            "pr",
            "waiting_review",
            owner=ME,
            activity=working_days_ago(1 if n < 3 else 5),
        )
    for n in range(3):
        add(
            f"tracker:lib#{500 + n}",
            "review_request",
            "requested",
            owner=f"dev{n}",
            waiting_on=ME,
            activity=ago(1 + n),
        )
    for n in range(2):
        add(
            f"tracker:lib#{510 + n}",
            "review_request",
            "requested",
            now="approved_by_other",
            owner=f"dev{n}",
            waiting_on=ME,
        )
    add(
        "tracker:lib#520",
        "review_request",
        "requested",
        now="stale_request",
        owner="dev3",
        waiting_on=ME,
        activity=ago(270),
    )
    add("tracker:app#600", "pr", "approved_green", owner=ME, activity=ago(0.2))
    # The person's own change waiting on its reviewer (0.2.2 filed it under the person).
    add(
        "tracker:lib#530",
        "pr",
        "changes_requested",
        now="waiting_review",
        owner=ME,
        waiting_on="dev4",
    )
    for n in range(2):
        add(f"tracker:app#{700 + n}", "ask", "unanswered", activity=ago(1 + n), actor=f"dev{n}")
    for n, source in enumerate(["mail", "mail", "mail", "mail", "notes", "notes"]):
        add(
            f"{source}:m{n}",
            "ask",
            "unanswered",
            source=source,
            activity=ago(0.5 + n),
            actor=f"colleague{n}",
        )
    assert len(rows) == 69
    return rows


def stage_sql(with_times: bool, with_comments: bool = False) -> str:
    """One INSERT of every row; the 0.2.3 collector adds the source times and actor,
    the 0.2.5 one the last comment."""
    columns = (
        "sweep_id, source, key, system, kind, url, title, status, owner, waiting_on, "
        "last_verified_at, evidence_line, attrs"
    )
    values = (
        "$sweep, r->>'source', r->>'key', r->>'source', r->>'kind', "
        "'https://example.org/' || (r->>'key'), r->>'title', r->>'{status}', r->>'owner', "
        "r->>'waiting_on', now(), 'seen in a test', r->'attrs'"
    )
    if with_times:
        columns += ", updated_at, last_activity_at, last_actor"
        values += (
            ", CAST(r->>'activity' AS TIMESTAMPTZ), CAST(r->>'activity' AS TIMESTAMPTZ), "
            "r->>'actor'"
        )
        values = values.replace("{status}", "now")
    else:
        values = values.replace("{status}", "status")
    if with_comments:
        columns += ", last_comment, asks_me"
        values += ", r->>'comment', CAST(r->>'asks_me' AS BOOLEAN)"
    return (
        f"INSERT INTO w.stage_items ({columns}) SELECT {values} "
        "FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
    )


async def full_sweep(
    env: Any,
    ledger: str,
    release: Path,
    rows: list[dict[str, Any]],
    *,
    with_times: bool,
    with_comments: bool = False,
) -> str:
    steps = json.loads((release / "sweep.json").read_text())["steps"]
    open_sql = next(s for s in steps if s["name"] == "open")["tool_call"]["args"]["sql"]
    sweep_id = "sw_" + uuid4().hex
    await sql(
        env,
        agent(),
        ledger,
        open_sql,
        sweep=sweep_id,
        mode="full",
        sources=json.dumps(SOURCES),
        key=None,
        request=None,
        run="full",
        reads="[]",
    )
    await sql(
        env,
        agent(),
        ledger,
        stage_sql(with_times, with_comments),
        sweep=sweep_id,
        rows=json.dumps(rows),
    )
    await sql(
        env,
        agent(),
        ledger,
        [f"INSERT INTO w.stage_status VALUES ($sweep, '{s}', true, NULL)" for s in SOURCES],
        sweep=sweep_id,
    )
    await sql(
        env,
        agent(),
        ledger,
        refreshing(json.loads((release / "merge.json").read_text()), release),
        sweep=sweep_id,
    )
    return sweep_id


# What a board agent following the engineering criteria decides: (key, verdict, reason,
# top). Everything not listed is judged waiting when its source says so, else watch;
# old work is left to the board's cleanup rule.
JUDGED: list[tuple[str, str, str | None, int | None]] = [
    ("tracker:app#600", "actionable", "ready", 1),
    ("tracker:lib#500", "actionable", "requested_of_me", 2),
    ("tracker:app#700", "actionable", "asked_me", 3),
    ("tracker:lib#501", "actionable", "requested_of_me", None),
    ("tracker:lib#502", "actionable", "requested_of_me", None),
    ("tracker:app#701", "actionable", "asked_me", None),
    ("mail:m0", "actionable", "asked_me", None),
    ("mail:m1", "actionable", "asked_me", None),
    ("notes:m4", "actionable", "asked_me", None),
    ("tracker:app#403", "actionable", "chase", None),
    ("tracker:app#404", "actionable", "chase", None),
    ("tracker:svc#100", "actionable", "assigned_to_me", None),
    ("mail:m2", "actionable", "asked_me", None),
    ("tracker:lib#530", "waiting", None, None),
    ("mail:m3", "noise", None, None),
    ("notes:m5", "actionable", "asked_me", None),
]
MERGED = {"mail:m3": "mail:m2"}
WHY = {
    "ready": ("Approved and green since this morning", "Merge it"),
    "requested_of_me": ("A colleague asked you by name yesterday", "Review it"),
    "asked_me": ("Asked you directly, no answer yet", "Reply"),
    "chase": ("Nobody was asked to review it for a week", "Request a reviewer"),
    "assigned_to_me": ("Assigned to you, quiet for three days", "Post a status or unassign"),
}


async def curate(env: Any, ledger: str, sweep_id: str) -> dict[str, Any]:
    """The curate step: the stubbed agent stages its judgement, the curated SQL keeps it."""
    await curate_open(env, ledger, sweep_id)
    rows = [
        {
            "item_id": r["id"],
            "verdict": "waiting" if r["lane"] == "waiting" else "watch",
            "why": None,
            "next_step": None,
        }
        for r in await read_all(env, ledger, "SELECT id, lane FROM w.curate_input ORDER BY id")
    ]
    judged = {key: (verdict, reason, top) for key, verdict, reason, top in JUDGED}
    staged = []
    for rank, (key, (verdict, reason, top)) in enumerate(judged.items(), start=1):
        staged.append(
            {
                "item_id": key,
                "verdict": verdict,
                "reason": reason,
                "rank": rank,
                "top": top,
                "why": WHY[reason][0] if reason else "Not your move",
                "next_step": WHY[reason][1] if reason else None,
                "merge_into": MERGED.get(key),
            }
        )
    staged += [r for r in rows if r["item_id"] not in judged]
    # One row the agent made up: the curated step drops it, it never becomes an item.
    staged.append(
        {
            "item_id": "tracker:made#1",
            "verdict": "actionable",
            "reason": "asked_me",
            "why": "x",
            "next_step": "y",
        }
    )
    await sql(
        env,
        agent(),
        ledger,
        [
            "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step, rank, "
            "top, priority, merge_into) SELECT $sweep, r->>'item_id', r->>'verdict', r->>'reason', "
            "r->>'why', r->>'next_step', CAST(r->>'rank' AS INTEGER), CAST(r->>'top' AS INTEGER), "
            "NULL, r->>'merge_into' FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
        ],
        sweep=sweep_id,
        rows=json.dumps(staged),
    )
    curated = refreshing(json.loads((ROOT / "curated.json").read_text()))
    return (await sql(env, agent(), ledger, curated, sweep=sweep_id, top_n="3"))["rows"][0]


async def board_block(env: Any, ledger: str, block_id: str) -> list[dict[str, Any]]:
    labels = json.loads((ROOT / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{[qt]:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (ROOT / "board.rich.json").read_text(),
    ).replace("${timezone}", "UTC")
    payload = json.loads(raw)
    blocks = board_blocks(payload)
    if block_id == "day":
        query = next(b for b in blocks if b["type"] == "markdown")["content"]["query"]
    else:
        query = next(b for b in blocks if b.get("id") == block_id)["rows"]["query"]
    query = query.replace("ledger.", "w.")
    if block_id == "rest":
        # More rows than one data_sql preview: read it in pages, in no particular order.
        return await read_all(env, ledger, f"SELECT * FROM ({query}) ORDER BY key")
    data = await sql(env, owner_actor(OWNER), ledger, query)
    assert not data["truncated"]
    return data["rows"]


async def update(
    env: Any, configuration_id: str, monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any]
) -> None:
    """The Cognis that ships this release updates the setup in place."""
    monkeypatch.undo()
    bundled_packages.cache_clear()
    async with env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    service = await make_service(env)
    plan = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {
                "package_id": BOARD,
                "configuration_id": configuration_id,
                "action": "configure",
                "config": cfg,
            }
        ),
    )
    assert plan.package_version == json.loads((ROOT / "cognis-package.json").read_text())["version"]
    (ledger_op,) = [op for op in plan.operations if op.resource_key == "ledger"]
    assert ledger_op.action == "update"
    applied = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert applied.status == "applied", applied


LANES = "SELECT lane, count(*) AS n FROM w.items WHERE lane <> 'done' GROUP BY lane ORDER BY lane"
BUCKETS = "SELECT bucket, count(*) AS n FROM w.board_focus GROUP BY bucket ORDER BY bucket"


@pytest.mark.parametrize("bundled_release", ["0_2_2"], indirect=True)
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_real_shaped_board_updates_and_its_first_curation_focuses_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
    backend: str,
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        # Every day is a working day, so Next up does not depend on today's weekday.
        cfg["working_hours"] = {"days": [1, 2, 3, 4, 5, 6, 7], "start": "08:00", "end": "18:00"}
        configuration_id, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = ledger_rows()
        await full_sweep(env, ledger, bundled_release, rows, with_times=False)
        before = {r["lane"]: r["n"] for r in await read_all(env, ledger, LANES)}
        assert before == {"needs_you": 69}

        for source, icon in zip(
            cfg["sources"],
            ["pull_request", "mail", "alert", "https://example.org/notes.png"],
            strict=True,
        ):
            source["icon"] = icon
        cfg["sources"][3]["scope"] = "the open questions section of each note"
        await update(env, configuration_id, monkeypatch, cfg)
        sweep_id = await full_sweep(env, ledger, ROOT, rows, with_times=True)
        result = await curate(env, ledger, sweep_id)
        assert (result["items"], result["rejected"]) == (69, 1)

        buckets = {r["bucket"]: r["n"] for r in await read_all(env, ledger, BUCKETS)}
        needs_you = sum(buckets.get(b, 0) for b in ("top", "next", "more", "triage"))
        assert needs_you <= 15, buckets
        assert buckets["top"] == 3 and buckets["next"] == 7
        # Stale own issues, conflicting changes and the old review request (a cleanup status).
        assert buckets["cleanup"] == 20, (
            buckets,
            await read_all(
                env,
                ledger,
                "SELECT id, bucket, judged_lane, verdict, idle_days, lane FROM w.board_focus "
                "WHERE bucket = 'cleanup' ORDER BY id",
            ),
        )
        assert buckets["signals"] == 13
        assert buckets["hidden"] == 1

        top = await board_block(env, ledger, "top")
        nxt = await board_block(env, ledger, "next_up")
        assert [r["key"] for r in top] == ["tracker:app#600", "tracker:lib#500", "tracker:app#700"]
        # Next up follows the curated rank, not the source's order or time.
        expected = [k for k, v, _, t in JUDGED if v == "actionable" and t is None][:7]
        assert [r["key"] for r in nxt] == expected
        for row in top + nxt:
            assert row["reason_label"] and "→" in row["note"], row
            assert not row["key"].startswith("ops:")
        assert {r["priority_level"] for r in top} == {"urgent"}
        assert {r["priority_level"] for r in nxt} == {"high"}

        rest = await board_block(env, ledger, "rest")
        # One line per group; the list counts its rows beside it.
        assert sum(r["grp"] == "Old items: rebase, close or unassign?" for r in rest) == 20
        assert sum(r["grp"].startswith("Signals in ") for r in rest) == 13
        firing = next(r for r in rest if r["key"] == "ops:alert0")
        assert firing["note"] == "firing for 10 d"
        assert all(r["priority_level"] for r in rest)
        # The person's own change waiting on a reviewer is under Everything else, Waiting.
        waiting = next(r for r in rest if r["key"] == "tracker:app#400")
        assert (waiting["bucket"], waiting["priority_level"]) == ("waiting", "low")
        assert waiting["grp"] == "Waiting on others"

        (summary,) = await board_block(env, ledger, "day")
        # Coverage names only the exceptions: a declared scope read in full is none.
        # The line also counts what is collapsed: signals and watch.
        # The first decision is its own paragraph in bold; the counts are fine print.
        counted = re.fullmatch(
            r"\*\*.+\.\*\*.*\n\n<small>3 to do · 7 next · 4 more for you · 4 waiting on others · "
            r"13 signals · (\d+) to watch · 20 to clean up\. \[All 4 sources read \d\d:\d\d\]\(#sources\)</small>",
            # As read: without the Markdown escapes that keep collected text literal.
            re.sub(r"\\(.)", r"\1", summary["value"]),
        )
        assert counted, summary["value"]
        assert int(counted[1]) == sum(r["bucket"] == "watch" for r in rest) > 0

        # The person's own priority wins over the curation and the cleanup rule.
        actions = json.loads((ROOT / "board.rich.json").read_text())["actions"]
        set_priority = actions["set_priority"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            [re.sub(r"\$\{q:[a-z_]+\}", "text", s) for s in set_priority],
            key="tracker:svc#200",
            priority="urgent",
        )
        (mine,) = await read_all(
            env,
            ledger,
            "SELECT bucket, effective_priority FROM w.board_focus WHERE id = 'tracker:svc#200'",
        )
        assert mine == {"bucket": "next", "effective_priority": "urgent"}
        # Nobody but the person sets it.
        with pytest.raises(AssertionError, match="prefs_by_person"):
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.prefs (item_id, priority, set_at) VALUES ('tracker:svc#201', 'low', now())",
            )

        # The updated board document, rendered as previews and exports render it, shows
        # what the curation wrote, without a contents list.
        await assert_static_board_shows_curation(env, resources["board"])


async def assert_static_board_shows_curation(env: Any, board: str) -> None:
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
    await hydrate_deliverable_payload(head, env.store)
    page = await prepare_deliverable_html(
        head, artifact_store=env.store, session_factory=env.factory
    )
    overview = page.split('id="toc"')[0] if 'id="toc"' in page else page
    assert 'class="rich-toc' not in page and 'id="toc"' not in page
    lists = re.findall(r'<ul class="rich-item-list">(.*?)</ul>', overview, re.S)
    top, nxt = lists[0], lists[1]
    first = re.findall(r"<li[^>]*>(.*?)</li>", top, re.S)[0]
    # Title, reason, the why and next step, the priority glyph, the kind's state icon and
    # the source's icon.
    assert "Move billing jobs to the new queue" in first
    assert '<strong class="rich-item-badge">Ready for you</strong>' in first
    assert "Approved and green since this morning → Merge it" in first
    assert 'class="rich-item-priority priority-urgent"' in first
    assert 'class="rich-item-icon"' in first
    assert 'class="rich-item-source-icon"' in first
    assert len(re.findall(r"<li[ >]", top)) == 3 and len(re.findall(r"<li[ >]", nxt)) == 7
    # The curation's high, and urgent for the item the person raised above.
    assert nxt.count('class="rich-item-priority priority-high"') == 6
    assert nxt.count('class="rich-item-priority priority-urgent"') == 1
    # The rest is groups that open on tap: one line per area for the signals, Waiting
    # and Cleanup with their counts, all closed at first.
    groups = re.findall(
        r'<details class="rich-item-group"( open)?><summary><span class="rich-item-group-name">'
        r'(.*?)</span><span class="rich-item-group-count">(\d+)</span>',
        page,
    )
    names = {html.unescape(name): int(count) for _, name, count in groups}
    assert not any(is_open for is_open, _, _ in groups), names
    assert names["Old items: rebase, close or unassign?"] > 0, names
    assert names["Watch"] > 0, names
    # The signals of an area are one closed line with their count that opens in place too.
    assert names["Signals in Operations"] == 13, names
    assert 'class="rich-item-group rich-item-group-summary"' not in page
    # A source's image icon is not fetched and never shows as text.
    assert "example.org/notes.png" not in page
    # Print does not fold groups: the PDF keeps the rows of a closed group.
    hidden = re.search(
        r'<details class="rich-item-group">.*?<span class="rich-item-title">(.*?)</span>',
        page,
        re.S,
    )
    assert hidden
    reader = PdfReader(BytesIO((await render_pdf_bytes(page)).content))
    text = " ".join((p.extract_text() or "") for p in reader.pages)
    assert " ".join(html.unescape(hidden.group(1)).split()) in " ".join(text.split())

    # The text version written with each revision (what a reader without the rendered
    # page sees) has the same structure.
    evaluation = await data_service(env.factory).evaluate(
        head, {}, timeout=DOCUMENT_EVALUATION_TIMEOUT_SECONDS
    )
    text = render_rich_markdown(
        evaluated_payload(head.rich_payload, evaluation),
        title="Board",
        full_view_link=None,
        deliverable_id="",
        fallback_text="",
    )
    lines = text.split("\n")
    # A heading of the section in Today's main column.
    top_at = next(n for n, line in enumerate(lines) if re.fullmatch(r"#+ Top 3 today", line))
    assert lines[top_at + 2 : top_at + 4] == [
        "- ! Move billing jobs to the new queue — Ready for you, Work  ",
        "  Approved and green since this morning → Merge it",
    ]
    assert "- ▮▮▮ Bump the database driver — Requested of you, Request  " in lines
    # Each closed group is one line with its count and none of its items.
    for name, count in {**names, "Signals in Operations": 13}.items():
        at = lines.index(f"- {name} ({count})")
        assert not lines[at + 1].startswith("  "), lines[at : at + 3]
    # Sections that found nothing leave no definitions behind; tables keep their rows.
    assert "Row key" not in text and "_column" not in text and "SELECT" not in text, text
    assert "## Proposals" not in text
    # Each source is one line with when it was read.
    assert any(line.startswith("- Mail — Read ") for line in lines), [
        line for line in lines if "Mail" in line
    ]


def staged(key: str, kind: str, status: str, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "key": key,
        "source": key.split(":")[0],
        "kind": kind,
        "now": status,
        "title": title,
        "owner": extra.get("owner"),
        "waiting_on": extra.get("waiting_on"),
        "activity": extra.get("activity", ago(1)),
        "actor": "someone",
        "attrs": extra.get("attrs"),
        "comment": extra.get("comment"),
        "asks_me": extra.get("asks_me"),
    }


async def test_a_signal_that_gets_worse_and_its_related_ones_come_back_to_the_top(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        cfg["working_hours"] = {"days": [1, 2, 3, 4, 5, 6, 7], "start": "08:00", "end": "18:00"}
        # Only the signals of the sites that count may ever be promoted.
        cfg["signals"] = {
            "promote_only": {"attribute": "site", "values": ["East", "west", "SOUTH"]}
        }
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]

        def alert(key: str, status: str, site: str, **extra: Any) -> dict[str, Any]:
            # Firing for three days, as the monitoring source states it.
            attrs = {"alertname": "DiskFilling", "site": site, "startsAt": ago(3)}
            return staged(key, "alert", status, f"Disk filling on {site}", attrs=attrs, **extra)

        ask = staged(
            "tracker:app#7",
            "pr",
            "waiting_review",
            "Split the importer",
            owner=ME,
            comment="Reviewer asks whether the retry limit should be configurable",
            asks_me=True,
        )
        rows = [
            alert("ops:disk-a", "firing_warning", "east"),
            alert("ops:disk-b", "firing_warning", "east"),
            alert("ops:disk-c", "firing_warning", "west"),
            ask,
            alert("ops:disk-s", "firing_critical", "staging"),
            alert("ops:disk-n", "firing_critical", "west", owner=ME),
        ]
        await full_sweep(env, ledger, ROOT, rows, with_times=True, with_comments=True)

        async def focus() -> dict[str, dict[str, Any]]:
            found = await read_all(
                env,
                ledger,
                "SELECT id, bucket, effective_priority, escalated_at, last_comment, asks_me "
                "FROM w.board_focus",
            )
            return {r["id"]: r for r in found}

        first = await focus()
        # Unjudged and not escalated: each stays in its area's line with no priority of
        # its own, also when it is critical or the person owns it, below the ask.
        assert {
            (first[k]["bucket"], first[k]["effective_priority"])
            for k in ("ops:disk-a", "ops:disk-b", "ops:disk-c", "ops:disk-s", "ops:disk-n")
        } == {("signals", "low")}
        # The curation sees what the last comment says and whether it asks the person.
        judged = {r["id"]: r for r in await read_all(env, ledger, "SELECT * FROM w.curate_input")}
        assert judged["tracker:app#7"]["last_comment"] == ask["comment"]
        assert judged["tracker:app#7"]["asks_me"] is True

        # One alert turns critical: it escalates, and so does the other one on the same
        # site (same group), but not the one elsewhere. When it started stays as it was.
        rows[0] = alert("ops:disk-a", "firing_critical", "east")
        await full_sweep(env, ledger, ROOT, rows, with_times=True, with_comments=True)
        second = await focus()
        assert second["ops:disk-a"]["escalated_at"] is not None
        for key in ("ops:disk-a", "ops:disk-b"):
            assert (second[key]["bucket"], second[key]["effective_priority"]) == (
                "top",
                "urgent",
            ), key
        assert second["ops:disk-c"]["bucket"] == "signals"
        (attrs,) = await read_all(
            env, ledger, "SELECT CAST(attrs AS VARCHAR) AS a FROM w.items WHERE id = 'ops:disk-a'"
        )
        assert json.loads(attrs["a"])["started_at"] == ago(3)

        # A later sweep at the same severity keeps the time it escalated.
        escalated = second["ops:disk-a"]["escalated_at"]
        await full_sweep(env, ledger, ROOT, rows, with_times=True, with_comments=True)
        assert (await focus())["ops:disk-a"]["escalated_at"] == escalated

        # A rise counts even when the source still reports an old escalation time, and a
        # new comment that asks nothing does not keep the old one's question.
        rows[2] = alert("ops:disk-c", "firing_critical", "west")
        rows[2]["attrs"]["escalated_at"] = ago(5)
        rows[3] = {**ask, "comment": "Thanks, merged the follow-up", "asks_me": None}
        await full_sweep(env, ledger, ROOT, rows, with_times=True, with_comments=True)
        third = await focus()
        assert third["ops:disk-c"]["bucket"] == "top"
        assert (third["tracker:app#7"]["last_comment"], third["tracker:app#7"]["asks_me"]) == (
            "Thanks, merged the follow-up",
            None,
        )

        # The curation's high_severity_signal promotes a signal of a site that counts;
        # any other reason, or a site that does not count, leaves it in its line.
        rows.append(alert("ops:disk-w", "firing_warning", "south"))
        rows.append(alert("ops:disk-v", "firing_warning", "south"))
        sweep_id = await full_sweep(env, ledger, ROOT, rows, with_times=True, with_comments=True)
        judged = {"verdict": "actionable", "why": "Disk fills", "next_step": "Free it"}
        await stage_curation(
            env,
            ledger,
            sweep_id,
            [
                {"item_id": "ops:disk-w", "reason": "high_severity_signal", **judged},
                {"item_id": "ops:disk-v", "reason": "asked_me", "priority": "urgent", **judged},
                {"item_id": "ops:disk-s", "reason": "high_severity_signal", **judged},
            ],
        )
        fourth = await focus()
        assert (fourth["ops:disk-w"]["bucket"], fourth["ops:disk-w"]["effective_priority"]) == (
            "top",
            "urgent",
        )
        for key in ("ops:disk-v", "ops:disk-s"):
            assert (fourth[key]["bucket"], fourth[key]["effective_priority"]) == (
                "signals",
                "low",
            ), key


async def curate_open(env: Any, ledger: str, sweep_id: str) -> None:
    """The curate_open step: records what the curation reads."""
    steps = json.loads((ROOT / "sweep.json").read_text())["steps"]
    step = next(s for s in steps if s["name"] == "curate_open")["tool_call"]["args"]
    await sql(env, agent(), ledger, step["sql"], sweep=sweep_id)


async def stage_curation(env: Any, ledger: str, sweep_id: str, rows: list[dict[str, Any]]) -> None:
    await curate_open(env, ledger, sweep_id)
    await sql(
        env,
        agent(),
        ledger,
        [
            "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step, rank, "
            "top, priority, merge_into, defer_until, tracked_in) SELECT $sweep, r->>'item_id', "
            "r->>'verdict', r->>'reason', r->>'why', r->>'next_step', CAST(r->>'rank' AS INTEGER), "
            "CAST(r->>'top' AS INTEGER), r->>'priority', NULL, r->>'defer_until', r->>'tracked_in' "
            "FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
        ],
        sweep=sweep_id,
        rows=json.dumps(rows),
    )
    curated = refreshing(json.loads((ROOT / "curated.json").read_text()))
    await sql(env, agent(), ledger, curated, sweep=sweep_id, top_n="2")


async def run_action(env: Any, ledger: str, name: str, **params: Any) -> Any:
    actions = json.loads((ROOT / "board.rich.json").read_text())["actions"]
    statements = actions[name]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
    return await sql(
        env,
        owner_actor(OWNER),
        ledger,
        [re.sub(r"\$\{q:[a-z_]+\}", "text", s).replace("${timezone}", "UTC") for s in statements],
        **params,
    )


async def test_each_section_puts_priority_first_and_deferred_work_waits(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        # Every day is a working day here; the off-day rule is checked at the end.
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            [
                "UPDATE w.meta SET value = '{\"days\": [1, 2, 3, 4, 5, 6, 7]}' WHERE key = 'hours'",
                "UPDATE w.meta SET value = '{\"top_n\": 2}' WHERE key = 'curation'",
                # The board view below renders times in UTC too.
                "UPDATE w.meta SET value = 'UTC' WHERE key = 'timezone'",
            ],
        )
        rows = [
            # A critical alert that started an hour ago: nobody judged it yet.
            staged(
                "ops:fresh",
                "alert",
                "firing_critical",
                "Checkout errors above threshold",
                activity=ago(0.04),
                attrs={"started_at": ago(0.04)},
            ),
            staged(
                "mail:read", "ask", "unanswered", "Could you read the design note?", activity=ago(6)
            ),
            staged("tracker:app#1", "pr", "approved_green", "Ship the cache", owner=ME),
            staged(
                "tracker:lib#1",
                "review_request",
                "requested",
                "Review the driver bump",
                owner="dev1",
                waiting_on=ME,
            ),
            staged(
                "tracker:lib#2",
                "review_request",
                "requested",
                "Review the form split",
                owner="dev2",
                waiting_on=ME,
            ),
            staged(
                "tracker:app#2",
                "pr",
                "waiting_review",
                "Rework the importer",
                owner=ME,
                activity=ago(5),
            ),
            staged("mail:todo", "ask", "unanswered", "Send the travel form", activity=ago(1)),
            staged("mail:promo", "ask", "unanswered", "Join the webinar", activity=ago(1)),
        ]
        sweep_id = await full_sweep(env, ledger, ROOT, rows, with_times=True)

        later = (NOW + timedelta(days=10)).date().isoformat()

        def judged(key: str, reason: str, rank: int, priority: str, **extra: Any) -> dict[str, Any]:
            return {
                "item_id": key,
                "verdict": "actionable",
                "reason": reason,
                "why": "Why",
                "next_step": "Next",
                "rank": rank,
                "priority": priority,
                **extra,
            }

        await stage_curation(
            env,
            ledger,
            sweep_id,
            [
                # The curation put a six-day-old reading ask first in Today's top.
                judged("mail:read", "asked_me", 1, "normal", top=1),
                judged("tracker:app#1", "ready", 2, "high", top=2),
                judged("tracker:lib#2", "requested_of_me", 3, "low"),
                judged("tracker:lib#1", "requested_of_me", 4, "high"),
                # It says it waits until the reviewer is back from leave.
                judged("tracker:app#2", "chase", 5, "normal", defer_until=later),
                # A signal is never deferred.
                {"item_id": "ops:fresh", "verdict": "watch", "rank": 6, "defer_until": later},
                # The person already keeps it on their todo list.
                judged("mail:todo", "asked_me", 7, "high", tracked_in="todo list"),
                {"item_id": "mail:promo", "verdict": "noise", "rank": 8},
            ],
        )

        async def buckets() -> dict[str, str]:
            rows = await read_all(env, ledger, "SELECT id, bucket FROM w.board_focus")
            return {r["id"]: r["bucket"] for r in rows}

        # The fresh critical alert (though the curation only watched it) and the higher
        # priority take Today's top; the reading ask follows in Next up by priority, ahead
        # of the low one the curation ranked first.
        top = await board_block(env, ledger, "top")
        assert [(r["key"], r["priority_level"]) for r in top] == [
            ("ops:fresh", "urgent"),
            ("tracker:app#1", "high"),
        ]
        nxt = await board_block(env, ledger, "next_up")
        assert [(r["key"], r["priority_level"]) for r in nxt] == [
            ("tracker:lib#1", "high"),
            ("mail:read", "normal"),
            ("tracker:lib#2", "low"),
        ]

        # The deferred change waits in its own group until the day it named.
        rest = {r["key"]: r for r in await board_block(env, ledger, "rest")}
        deferred = rest["tracker:app#2"]
        assert deferred["bucket"] == "deferred"
        assert deferred["grp"] == "Deferred: set a priority to bring one back"
        day = (NOW + timedelta(days=10)).strftime("%d.%m.")
        assert deferred["note"] == f"Until {day} · Why"
        # What the person tracks elsewhere waits under watch with where: found by the
        # curation, or linked to a journal entry.
        assert (rest["mail:todo"]["bucket"], rest["mail:todo"]["note"]) == (
            "watch",
            "Tracked in todo list",
        )
        await run_action(env, ledger, "link_journal", key="tracker:lib#2", journal_item="j_1")
        rest = {r["key"]: r for r in await board_block(env, ledger, "rest")}
        assert (rest["tracker:lib#2"]["bucket"], rest["tracker:lib#2"]["note"]) == (
            "watch",
            "Tracked in the journal",
        )
        await run_action(env, ledger, "link_journal", key="tracker:lib#2", journal_item="")
        # The person's priority brings it back.
        await run_action(env, ledger, "set_priority", key="tracker:app#2", priority="normal")
        assert (await buckets())["tracker:app#2"] == "next"
        # Also what the curation judged noise: it goes where its source puts it.
        assert (await buckets())["mail:promo"] == "hidden"
        await run_action(env, ledger, "set_priority", key="mail:promo", priority="low")
        assert (await buckets())["mail:promo"] == "next"

        # Outside working days only signals, urgent items and what is due before the
        # next working day stay in Today's top and Next up.
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "UPDATE w.meta SET value = to_json({'days': list_filter(range(1, 8), d -> d <> isodow("
            "CAST(timezone('UTC', now()) AS DATE)))}) WHERE key = 'hours'",
        )
        await run_action(env, ledger, "set_priority", key="tracker:lib#2", priority="urgent")
        off = await buckets()
        assert off["ops:fresh"] == "top" and off["tracker:lib#2"] == "next"
        assert {
            off[k] for k in ("tracker:app#1", "tracker:lib#1", "mail:read", "tracker:app#2")
        } == {"more"}

        # The person moves an item (a drop or Move to): it shows where they put it, ahead
        # of what the curation placed there, and its undo puts back the place it left.
        first = await run_action(env, ledger, "place", key="tracker:lib#1", place="top")
        top = await board_block(env, ledger, "top")
        assert top[0]["key"] == "tracker:lib#1"
        second = await run_action(env, ledger, "place", key="tracker:lib#1", place="watch")
        assert (await buckets())["tracker:lib#1"] == "watch"
        # An undo of the earlier move no longer applies.
        with pytest.raises(AssertionError):
            await run_action(env, ledger, "unplace", key="tracker:lib#1", at=first["rows"][0]["at"])
        await run_action(env, ledger, "unplace", key="tracker:lib#1", at=second["rows"][0]["at"])
        assert (await buckets())["tracker:lib#1"] == "top"
        with pytest.raises(AssertionError):
            await run_action(
                env, ledger, "unplace", key="tracker:lib#1", at=second["rows"][0]["at"]
            )
        # A move the person makes with a priority set keeps the priority; undoing the
        # only move leaves the item where the board puts it.
        third = await run_action(env, ledger, "place", key="tracker:lib#2", place="more")
        assert (await buckets())["tracker:lib#2"] == "more"
        await run_action(env, ledger, "unplace", key="tracker:lib#2", at=third["rows"][0]["at"])
        assert (await buckets())["tracker:lib#2"] == "next"
        prefs = await read_all(
            env, ledger, "SELECT item_id, priority, place FROM w.prefs ORDER BY item_id"
        )
        assert {r["item_id"]: (r["priority"], r["place"]) for r in prefs}["tracker:lib#2"] == (
            "urgent",
            None,
        )
        with pytest.raises(AssertionError):
            await run_action(env, ledger, "place", key="tracker:lib#2", place="elsewhere")


async def test_the_items_of_one_journal_item_show_once(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = [
            staged("mail:b1", "ask", "unanswered", "Lunch on Friday?", activity=ago(1)),
            # Three items the person linked to one Journal item.
            staged("tracker:app#0", "pr", "approved_green", "Cache design", owner=ME, activity=ago(3)),
            staged("tracker:app#1", "pr", "approved_green", "Ship the cache", owner=ME, activity=ago(2)),
            staged("tracker:app#2", "pr", "approved_green", "Ship the cache docs", owner=ME, activity=ago(1)),
            # A newer story linked to the same Journal item never hides the work.
            staged("tracker:app#9", "release", "published", "Cache 2.0 released", owner="dev1", activity=ago(0)),
        ]  # fmt: skip
        await full_sweep(env, ledger, ROOT, rows, with_times=True)
        await sql(
            env, owner_actor(OWNER), ledger,
            ["UPDATE w.items SET journal_item_id = 'j1' WHERE starts_with(id, 'tracker:app#')", *REFRESH],
        )  # fmt: skip

        async def shown() -> set[str]:
            rows = await read_all(
                env, ledger, "SELECT id FROM w.board_focus WHERE bucket NOT IN ('hidden', 'update')"
            )
            return {r["id"] for r in rows}

        # Of a Journal item's items the latest shows; the others are hidden.
        assert await shown() == {"mail:b1", "tracker:app#2"}
        story = "SELECT bucket FROM w.board_focus WHERE id = 'tracker:app#9'"
        assert await read_all(env, ledger, story) == [{"bucket": "update"}]
        # The curation merged the latest into an earlier one: that one shows instead.
        await sql(
            env, agent(), ledger,
            ["INSERT INTO w.curation (item_id, verdict, merge_into, fingerprint, sweep_id, curated_at) "
             "SELECT id, 'watch', 'tracker:app#1', fingerprint, 'sw_test', now() FROM w.items "
             "WHERE id = 'tracker:app#2'", *REFRESH],
        )  # fmt: skip
        assert await shown() == {"mail:b1", "tracker:app#1"}
        # The one the person touched shows instead, whatever came later.
        await run_action(env, ledger, "set_priority", key="tracker:app#0", priority="high")
        assert await shown() == {"mail:b1", "tracker:app#0"}

        # A move wins over a deferral and over the size of Today's top.
        await sql(
            env, owner_actor(OWNER), ledger,
            ["UPDATE w.meta SET value = CAST(json_merge_patch(value, '{\"top_n\": 1}') AS VARCHAR) WHERE key = 'curation'", *REFRESH],
        )  # fmt: skip
        await sql(
            env, agent(), ledger,
            ["INSERT INTO w.curation (item_id, verdict, fingerprint, sweep_id, curated_at, defer_until) "
             "SELECT id, 'watch', fingerprint, 'sw_test', now(), now() + INTERVAL 3 DAY FROM w.items WHERE id = 'mail:b1'", *REFRESH],
        )  # fmt: skip

        async def bucket(key: str) -> str:
            rows = await read_all(env, ledger, "SELECT id, bucket FROM w.board_focus")
            return {r["id"]: r["bucket"] for r in rows}[key]

        assert await bucket("mail:b1") == "deferred"
        await run_action(env, ledger, "place", key="tracker:app#0", place="top")
        await run_action(env, ledger, "place", key="mail:b1", place="top")
        assert (await bucket("mail:b1"), await bucket("tracker:app#0")) == ("top", "top")


async def test_an_own_item_whose_status_stays_unreadable_needs_the_person(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = [
            # The person's own changes whose check runs could not be read.
            staged("tracker:app#0", "pr", "unknown", "Quiet for a week", owner=ME, activity=working_days_ago(5)),
            staged("tracker:app#1", "pr", "unknown", "Moved yesterday", owner=ME, activity=working_days_ago(1)),
            # Someone else's change in the same state is not the person's move.
            staged("tracker:app#2", "pr", "unknown", "A colleague's change", owner="dev1", activity=working_days_ago(5)),
        ]  # fmt: skip
        await full_sweep(env, ledger, ROOT, rows, with_times=True)
        lanes = await read_all(env, ledger, "SELECT id, lane FROM w.items ORDER BY id")
        assert {r["id"]: r["lane"] for r in lanes} == {
            "tracker:app#0": "needs_you",
            "tracker:app#1": "watch",
            "tracker:app#2": "watch",
        }
        reasons = await read_all(env, ledger, "SELECT id, reason FROM w.item_lanes ORDER BY id")
        assert {r["id"]: r["reason"] for r in reasons}["tracker:app#0"] == "unreadable"
        shown = {
            r["key"]: r
            for block in ("top", "next_up", "rest", "requests", "workbench")
            for r in await board_block(env, ledger, block)
        }
        assert shown["tracker:app#0"]["reason_label"] == "Status unreadable"


async def test_the_next_full_sweep_judges_again_what_new_evidence_touched(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = [
            staged("mail:b1", "ask", "unanswered", "Lunch on Friday?", activity=ago(1)),
            staged("tracker:app#0", "pr", "approved_green", "Ship the cache", owner=ME, activity=ago(1)),
            staged("tracker:app#1", "pr", "approved_green", "Ship the docs", owner=ME, activity=ago(1)),
            staged("tracker:app#2", "pr", "approved_green", "Ship the tests", owner=ME, activity=ago(1)),
        ]  # fmt: skip
        await curate(env, ledger, await full_sweep(env, ledger, ROOT, rows, with_times=True))

        async def holds() -> dict[str, bool]:
            got = await read_all(env, ledger, "SELECT id, curated FROM w.curate_input")
            return {r["id"]: r["curated"] for r in got}

        assert await holds() == dict.fromkeys(
            ["mail:b1", "tracker:app#0", "tracker:app#1", "tracker:app#2"], True
        )
        # The person tracks one elsewhere, links one to a Journal item and snoozes one:
        # each is judged again, the rest holds.
        await run_action(env, ledger, "track", key="tracker:app#0", where="todo list")
        await run_action(env, ledger, "link_journal", key="tracker:app#1", journal_item="j_1")
        await sql(
            env, owner_actor(OWNER), ledger,
            ["UPDATE w.items SET snoozed_until = now() - INTERVAL 1 MINUTE WHERE id = 'tracker:app#2'", *REFRESH],
        )  # fmt: skip
        assert await holds() == {
            "mail:b1": True,
            "tracker:app#0": False,
            "tracker:app#1": False,
            "tracker:app#2": False,
        }
        # The first full sweep after it judges them again.
        await curate(env, ledger, await full_sweep(env, ledger, ROOT, rows, with_times=True))
        assert set((await holds()).values()) == {True}
        # New criteria: every open item is judged again.
        await sql(
            env, owner_actor(OWNER), ledger,
            ["UPDATE w.meta SET value = CAST(json_merge_patch(value, '{\"criteria\": \"Ship first.\"}') AS VARCHAR) WHERE key = 'curation'", *REFRESH],
        )  # fmt: skip
        assert set((await holds()).values()) == {False}


async def test_the_curation_rates_how_much_each_update_matters(tmp_path: Path) -> None:
    """An update's priority sizes its story: a judgement of an update without one is not
    applied, so the next curation judges it again."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["owners"] = [ME]
        del cfg["lanes"]
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = [
            staged("tracker:app/releases#1", "release", "published", "Release 2.0", owner="dev1"),
            staged("tracker:app/releases#2", "release", "published", "Release 2.1", owner="dev1"),
        ]
        sweep_id = await full_sweep(env, ledger, ROOT, rows, with_times=True)
        await stage_curation(
            env,
            ledger,
            sweep_id,
            [
                {"item_id": "tracker:app/releases#1", "verdict": "watch", "why": "Shipped"},
                {"item_id": "tracker:app/releases#2", "verdict": "watch", "why": "Shipped", "priority": "high"},
            ],
        )  # fmt: skip
        judged = await sql(
            env, agent(), ledger, "SELECT item_id, priority FROM w.curation ORDER BY item_id"
        )
        assert [(r["item_id"], r["priority"]) for r in judged["rows"]] == [
            ("tracker:app/releases#2", "high")
        ]
        stories = await sql(env, agent(), ledger, "SELECT id, size FROM w.updates ORDER BY id")
        assert {r["id"]: r["size"] for r in stories["rows"]}["tracker:app/releases#2"] == "large"
        (curated,) = (
            await sql(
                env,
                agent(),
                ledger,
                f"SELECT rejected FROM w.curations WHERE sweep_id = '{sweep_id}'",
            )
        )["rows"]
        assert curated["rejected"] == 1
