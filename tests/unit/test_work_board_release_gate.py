"""Release gate of the Work board: run before every release of the package.

One frozen synthetic ledger in the shape real boards have (tests/fixtures/
work_board_release_gate.json: 120 items over 5 sources, 30 signals, hand-entered
`manual:` keys, rows without URLs, a seed sweep written by hand, an own kind, owners,
lane overrides, areas and curation evidence) is set up on every earlier release this
test reaches, swept with that release's own SQL, then updated to the bundled release.
On the updated ledger a full sweep merges staged rows, a stubbed board agent curates,
and the board renders with live data and as a static document within the time budget.
Releases broke on real boards in each of these steps after passing narrower tests.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import duckdb
import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.channels.rich_markdown import render_rich_markdown
from cognis.core.deliverable_preview import prepare_deliverable_html
from cognis.core.evaluation_runtime import EvaluationRuntime
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.core.rich_data import (
    DOCUMENT_EVALUATION_TIMEOUT_SECONDS,
    data_service,
    evaluated_payload,
)
from cognis.core.rich_evaluation import data_sql
from cognis.core.schedule_precheck import PrecheckError, PrecheckIdle
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.models.workflow import CompletionDeliveryPolicy
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import Schedule
from cognis.store.queries import get_artifact_lineage_head, get_deliverable_lineage_head
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import ATLAS, BOARD, agent, refreshing, set_up, sql
from tests.unit.test_package_work_board_curation import curate_open
from tests.unit.test_package_work_board_update import (  # noqa: F401 - fixture
    FIXTURES,
    bundled_release,
    read_all,
)
from tests.unit.test_project_apps import PROJECT, seed_project
from tests.unit.test_work_board_sweep_engine import _engine

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).resolve().parents[2] / "cognis/system_skills/work-board"
GATE = json.loads((FIXTURES / "work_board_release_gate.json").read_text())
CURRENT = json.loads((ROOT / "cognis-package.json").read_text())["version"]


def _version(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.removeprefix("work_board_").split("_"))


# Every frozen earlier release from 0.2.2 on (the first with the current ledger shape).
RELEASES = sorted(
    (
        path.name.removeprefix("work_board_")
        for path in FIXTURES.glob("work_board_0_*")
        if path.is_dir()
        and _version(path.name) >= (0, 2, 2)
        and _version(path.name) < tuple(int(p) for p in CURRENT.split("."))
    ),
    key=lambda name: _version(name),
)


def gate_config() -> dict[str, Any]:
    return json.loads(json.dumps(GATE["config"]).replace('"$agent"', json.dumps(ATLAS)))


def fit(value: Any, schema: dict[str, Any]) -> Any:
    """The value as an older release's config schema takes it: unknown fields dropped."""
    if isinstance(value, dict) and schema.get("type") == "object" and "properties" in schema:
        known = schema["properties"]
        closed = schema.get("additionalProperties") is False
        return {
            key: fit(item, known.get(key, {}))
            for key, item in value.items()
            if key in known or not closed
        }
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [fit(item, schema["items"]) for item in value]
    return value


def release_config(release: Path) -> dict[str, Any]:
    schema = json.loads((release / "cognis-package.json").read_text())["config_schema"]
    return fit(gate_config(), schema)


def step_sql(release: Path, name: str, workflow: str = "sweep.json") -> list[str]:
    steps = json.loads((release / workflow).read_text())["steps"]
    return next(s for s in steps if s["name"] == name)["tool_call"]["args"]["sql"]


def used(statements: list[str], params: dict[str, Any]) -> dict[str, Any]:
    names = set(re.findall(r"\$([a-z_]+)", json.dumps(statements)))
    return {k: v for k, v in params.items() if k in names}


STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, owner, "
    "waiting_on, last_verified_at, evidence_line) SELECT $sweep, r->>'source', r->>'key', "
    "r->>'source', r->>'kind', r->>'url', r->>'title', r->>'status', r->>'owner', "
    "r->>'waiting_on', now(), 'seen in the gate' FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
)
# What collectors of the current release add: the source's times and last actor.
STAGE_TIMES = STAGE.replace(
    "evidence_line)", "evidence_line, updated_at, last_activity_at, last_actor)"
).replace(
    "'seen in the gate' ",
    "'seen in the gate', CAST(r->>'activity' AS TIMESTAMPTZ), "
    "CAST(r->>'activity' AS TIMESTAMPTZ), 'someone' ",
)


SOURCES = [s["id"] for s in GATE["config"]["sources"]]


async def open_sweep(env: Any, ledger: str, release: Path, mode: str) -> str:
    """A sweep of every source opened with a release's own open SQL, as its schedule
    runs it (the run is the mode)."""
    sweep_id = "sw_" + uuid4().hex
    open_sql = step_sql(release, "open")
    await sql(
        env,
        agent(),
        ledger,
        open_sql,
        **used(
            open_sql,
            {
                "sweep": sweep_id,
                "mode": mode,
                "sources": json.dumps(SOURCES),
                "key": None,
                "request": None,
                "run": mode,
                "reads": "[]",
            },
        ),
    )
    return sweep_id


async def full_sweep(env: Any, ledger: str, release: Path, *, times: bool) -> dict[str, Any]:
    """One full sweep of every source with a release's own open and merge SQL."""
    sources = SOURCES
    sweep_id = await open_sweep(env, ledger, release, "full")
    now = datetime.now(UTC)
    rows = json.dumps(
        [
            {**r, "activity": (now - timedelta(days=r["activity_days"])).isoformat()}
            for r in GATE["rows"]
        ]
    )
    await sql(env, agent(), ledger, STAGE_TIMES if times else STAGE, sweep=sweep_id, rows=rows)
    await sql(
        env,
        agent(),
        ledger,
        [f"INSERT INTO w.stage_status VALUES ($sweep, '{s}', true, NULL)" for s in sources],
        sweep=sweep_id,
    )
    merge = refreshing(json.loads((release / "merge.json").read_text()), release)
    (result,) = (await sql(env, agent(), ledger, merge, sweep=sweep_id))["rows"] or [{}]
    (swept,) = (
        await sql(
            env,
            agent(),
            ledger,
            f"SELECT finished_at IS NOT NULL AS done FROM w.sweeps WHERE sweep_id = '{sweep_id}'",
        )
    )["rows"]
    assert swept["done"], result
    return {"sweep_id": sweep_id, **result}


async def write_seed_by_hand(env: Any, ledger: str) -> None:
    seed = GATE["seed_sweep"]
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.sweeps (sweep_id, mode, sources, item_key, started_at, finished_at, coverage, "
        "gaps, new, changed, retired) VALUES ($id, $mode, CAST($sources AS JSON), NULL, "
        "now() - INTERVAL 2 DAY, now() - INTERVAL 2 DAY, CAST($sources AS JSON), '[]', $new, $changed, $retired)",
        id=seed["sweep_id"],
        mode=seed["mode"],
        sources=json.dumps(seed["sources"]),
        new=seed["new"],
        changed=seed["changed"],
        retired=seed["retired"],
    )


async def update(
    env: Any,
    configuration_id: str,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any] | None = None,
) -> None:
    """The bundled release updates the setup in place; its plan's checks find nothing."""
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
                "config": config or gate_config(),
            }
        ),
    )
    assert plan.package_version == CURRENT
    assert plan.warnings == [], plan.warnings
    applied = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert applied.status == "applied", applied


async def curate(env: Any, ledger: str, sweep_id: str) -> dict[str, Any]:
    """A stubbed board agent: the three newest requests of the person are the top, the
    rest of the person's items next or watch, the others by their lane."""
    await curate_open(env, ledger, sweep_id)
    judged = await read_all(env, ledger, "SELECT id, lane FROM w.curate_input ORDER BY id")
    assert len(judged) > 50, len(judged)
    mine = [r["id"] for r in judged if r["lane"] == "needs_you"]
    staged = [
        {
            "item_id": r["id"],
            "verdict": "actionable"
            if r["lane"] == "needs_you"
            else ("waiting" if r["lane"] == "waiting" else "watch"),
            "reason": "asked_me" if r["lane"] == "needs_you" else None,
            "why": "Asked in the gate" if r["lane"] == "needs_you" else "Not your move",
            "next_step": "Reply" if r["lane"] == "needs_you" else None,
            "rank": mine.index(r["id"]) + 1 if r["id"] in mine else None,
            "top": mine.index(r["id"]) + 1 if r["id"] in mine[:3] else None,
        }
        for r in judged
    ]
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step, rank, top, "
        "priority, merge_into) SELECT $sweep, r->>'item_id', r->>'verdict', r->>'reason', r->>'why', "
        "r->>'next_step', CAST(r->>'rank' AS INTEGER), CAST(r->>'top' AS INTEGER), NULL, NULL "
        "FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)",
        sweep=sweep_id,
        rows=json.dumps(staged),
    )
    curated = refreshing(json.loads((ROOT / "curated.json").read_text()))
    return (await sql(env, agent(), ledger, curated, sweep=sweep_id, top_n="3"))["rows"][0]


async def assert_board_renders(env: Any, board: str) -> None:
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
    await hydrate_deliverable_payload(head, env.store)

    started = time.monotonic()
    evaluation = await data_service(env.factory).evaluate(
        head, {}, timeout=DOCUMENT_EVALUATION_TIMEOUT_SECONDS, last_good=False
    )
    failed = {
        address: (block.status, block.diagnostic)
        for address, block in evaluation.blocks.items()
        if block.status in {"failed", "unavailable"}
    }
    assert not failed, failed

    page = await prepare_deliverable_html(
        head, artifact_store=env.store, session_factory=env.factory
    )
    text = render_rich_markdown(
        evaluated_payload(head.rich_payload, evaluation),
        title="Board",
        full_view_link=None,
        deliverable_id="",
        fallback_text="",
    )
    elapsed = time.monotonic() - started
    assert elapsed < DOCUMENT_EVALUATION_TIMEOUT_SECONDS, elapsed
    assert 'class="rich-item-list"' in page
    top = json.loads((ROOT / "locales/en.json").read_text())["section_top"]
    assert top in text and "SELECT" not in text


def real_shape_config() -> dict[str, Any]:
    """The gate's config as real setups write it: own areas with plain labels, sort and
    today, no own kinds, several owner IDs, and sources with an image and an icon name."""
    config = gate_config()
    config["kinds"] = []
    config["owners"] = ["person", "person@example.com", "person-alt"]
    for source in config["sources"]:
        source["kinds"] = [k for k in source["kinds"] if k != "chore"] or ["ask"]
        source.setdefault("icon", "mail")
    config["areas"] = [
        {
            "id": "operations",
            "label": "Operations",
            "match": {"families": ["signal"]},
            "presentation": "tab",
            "lanes": ["needs_you", "waiting", "watch"],
            "sort": [{"column": "severity", "dir": "desc"}],
            "group_by": ["name"],
            "today": "high_collapsed",
        },
        {
            "id": "code",
            "label": "Code",
            "match": {"systems": ["tracker"]},
            "presentation": "tab",
            "sort": [{"column": "updated_at", "dir": "desc"}],
            "today": "all",
        },
        {
            "id": "asks",
            "label": "Asks",
            "match": {"systems": ["mail", "chat", "notes"]},
            "presentation": "tab",
            "sort": [{"column": "first_seen_at", "dir": "asc"}],
            "today": "all",
        },
    ]
    return config


# What a real collector stages besides the gate's columns: labels, a project-board
# status, the last comment and whether it asks the person.
STAGE_REAL = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, owner, "
    "waiting_on, last_verified_at, evidence_line, updated_at, last_activity_at, last_actor, labels, "
    "attrs, last_comment, asks_me) SELECT $sweep, r->>'source', r->>'key', r->>'source', r->>'kind', "
    "r->>'url', r->>'title', r->>'status', r->>'owner', r->>'waiting_on', now(), 'seen in the gate', "
    "CAST(r->>'activity' AS TIMESTAMPTZ), CAST(r->>'activity' AS TIMESTAMPTZ), 'someone', r->'labels', "
    "r->'attrs', r->>'comment', CAST(r->>'asks' AS BOOLEAN) FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
)


# Work idle past curation.cleanup_after_days: key, kind, status, who it waits on, days idle,
# its source's own board status, and the Board column it belongs in.
OLD_WORK = [
    ("tracker:app#901", "pr", "waiting_review", "dana", 60, None, "backlog"),  # waiting
    ("tracker:app#902", "issue", "in_progress", "dana", 164, None, "backlog"),  # waiting
    ("tracker:app#903", "pr", "approved_pending", None, 90, None, "backlog"),  # watch
    ("tracker:app#904", "issue", "in_progress", "dana", 90, "In review", "in_review"),
]


def real_rows() -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    rows = [
        {
            "source": "tracker",
            "key": key,
            "kind": kind,
            "status": status,
            "title": f"Old work {key}",
            "url": f"https://example.org/{key}",
            "owner": "person",
            "waiting_on": waiting_on,
            "activity": (now - timedelta(days=days)).isoformat(),
            "attrs": {"board_status": board_status} if board_status else None,
        }
        for key, kind, status, waiting_on, days, board_status, _column in OLD_WORK
    ]
    for n, row in enumerate(r for r in GATE["rows"] if r["kind"] != "chore"):
        extra: dict[str, Any] = {"labels": ["bug", "p1"] if n % 3 == 0 else None}
        if row["kind"] in {"pr", "issue"}:
            extra["attrs"] = {
                "board_status": ["Todo", "In Progress", "In review", "Backlog"][n % 4],
                "number": n,
            }
        if row["kind"] == "alert":
            extra["attrs"] = {
                "name": row["title"],
                "severity": "critical" if n % 5 == 0 else "warning",
            }
        if row["kind"] in {"ask", "review_request"}:
            extra["comment"] = "Could you take a look?"
            extra["asks"] = True
        if row["kind"] == "review_request":
            # The source names its people: the board shows the name, not the login.
            extra["attrs"] = {"names": {row["owner"]: f"{row['owner'].title()} Example"}}
        if row["status"] == "waiting_reply":
            # Waiting on one of the person's own IDs: never "follow up with" themselves.
            extra["waiting_on"] = "person-alt"
        rows.append(
            {**row, **extra, "activity": (now - timedelta(days=row["activity_days"])).isoformat()}
        )
    return rows


@pytest.mark.parametrize("bundled_release", RELEASES[-1:], indirect=True)
async def test_a_real_setup_updates_and_every_binding_of_every_page_evaluates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        config = real_shape_config()
        for source in config["sources"]:
            source["image"] = await source_image(env, source["id"])
        config["sources"][0]["activity"] = {"what": "what the person did", "performer": "me"}
        for source in config["sources"]:
            source["conversations"] = False
        configuration_id, resources = await set_up(
            env,
            cfg=fit(
                config,
                json.loads((bundled_release / "cognis-package.json").read_text())["config_schema"],
            ),
        )
        ledger = resources["ledger"]
        sources = [s["id"] for s in config["sources"]]

        async def sweep(release: Path) -> str:
            sweep_id = await open_sweep(env, ledger, release, "full")
            await sql(
                env, agent(), ledger, STAGE_REAL, sweep=sweep_id, rows=json.dumps(real_rows())
            )
            await sql(
                env,
                agent(),
                ledger,
                [f"INSERT INTO w.stage_status VALUES ($sweep, '{s}', true, NULL)" for s in sources],
                sweep=sweep_id,
            )
            await sql(
                env,
                agent(),
                ledger,
                json.loads((release / "merge.json").read_text()),
                sweep=sweep_id,
            )
            # The sweep's refresh step: a job of its own, as the merge already takes
            # most of one job's time on a real board.
            if (release / "refresh.json").exists():
                await sql(env, agent(), ledger, json.loads((release / "refresh.json").read_text()))
            return sweep_id

        await sweep(bundled_release)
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
                    "config": config,
                }
            ),
        )
        assert plan.warnings == [], plan.warnings
        applied = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
        assert applied.status == "applied", applied

        swept = await sweep(ROOT)
        await curate(env, ledger, swept)
        await recap_a_year(env, ledger, swept, config["sources"][0]["id"])
        rows = await assert_every_page_evaluates(env, resources["board"])
        # People show by the name their source gives, and the person is never told to
        # follow up with themselves.
        holders = {row.get("holder") for row in rows}
        assert "Dev0 Example" in holders and "dev0" not in holders, sorted(map(str, holders))
        assert not [r for r in rows if "person-alt" in str(r.get("note") or "")]
        # Old work leaves the active columns in every lane, unless its source's board says so.
        columns = await read_all(
            env,
            ledger,
            "SELECT id, board_column FROM w.kanban WHERE id LIKE 'tracker:app#90_' ORDER BY id",
        )
        assert [(r["id"], r["board_column"]) for r in columns] == [(o[0], o[-1]) for o in OLD_WORK]
        await assert_every_binding_fits_memory(env, ledger, resources["board"], tmp_path)
        await assert_a_time_rule_refreshes_the_stored_focus(env, ledger)


async def recap_a_year(env: Any, ledger: str, sweep_id: str, source: str) -> None:
    """The recap steps of a full sweep on a ledger that holds a year of facts, with a
    stubbed writer: every due period is written within the statements' own time limit."""
    await sql(
        env,
        agent(),
        ledger,
        [
            'INSERT INTO w.acts (key, "at", day, who, verb, object, title, line, url, source, recorded_at) '
            "SELECT 'gate:' || n || '|finished|me', now() - INTERVAL (n // 40 + 1) DAY, "
            "CAST(now() - INTERVAL (n // 40 + 1) DAY AS DATE), 'me', 'finished', 'gate:' || n, "
            "'Synthetic work ' || n, 'What came of it, in one line of usual length', "
            "'https://example.org/' || n, $source, now() FROM range(14600) t(n)",
            "INSERT INTO w.act_stage_reads (sweep_id, source, part, from_day, to_day, complete, rows_read) "
            "SELECT $sweep, $source, 'all', history_from, today - 1, true, 40 FROM w.recap_settings",
        ],
        sweep=sweep_id,
        source=source,
    )
    steps = {
        n: json.loads((ROOT / f"{n}.json").read_text()) for n in ("acts", "recap_open", "recaps")
    }
    await sql(env, agent(), ledger, steps["acts"], sweep=sweep_id)
    (opened,) = (await sql(env, agent(), ledger, steps["recap_open"], sweep=sweep_id))["rows"]
    due = json.loads(opened["periods"])
    assert {p["period"] for p in due} == {"day", "week", "month"}, due
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.recap_stage (sweep_id, period, starts_on, n, section, topic, text, evidence) "
        "SELECT $sweep, f.period, f.starts_on, f.n, CASE f.period WHEN 'day' THEN 'done' WHEN 'week' "
        "THEN 'topic' ELSE 'outcome' END, NULL, 'I finished ' || f.title || '.', json_array(f.key) "
        "FROM w.recap_facts f WHERE f.n <= 7",
        sweep=sweep_id,
    )
    (written,) = (await sql(env, agent(), ledger, steps["recaps"], sweep=sweep_id))["rows"]
    assert written == {"written": len(due), "lines": 7 * len(due), "dropped": 0}


async def assert_a_time_rule_refreshes_the_stored_focus(env: Any, ledger: str) -> None:
    """Pages read the focus the last write stored. A snooze that ends between writes
    shows its item again once the sweep's precheck (plan.sql, then its refresh step)
    sees that the stored focus has expired."""
    plan = (ROOT / "plan.sql").read_text()
    refresh = json.loads((ROOT / "refresh.json").read_text())
    shown = "SELECT key FROM w.board_focus WHERE bucket IN ('top', 'next', 'more', 'triage')"
    (key,) = (await sql(env, owner_actor(OWNER), ledger, shown + " ORDER BY rank LIMIT 1"))["rows"]
    # The person snoozes it for a few seconds with the board's snooze action (long
    # enough for the checks before it ends on a loaded host).
    SNOOZE = 20
    labels = json.loads((ROOT / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{[qt]:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (ROOT / "board.rich.json").read_text(),
    )
    snooze = json.loads(raw.replace("${timezone}", "UTC"))["actions"]["snooze"]
    await sql(
        env,
        owner_actor(OWNER),
        ledger,
        snooze["workflow"]["steps"][0]["tool_call"]["args"]["sql"],
        key=key["key"],
        until=(datetime.now(UTC) + timedelta(seconds=SNOOZE)).isoformat(),
        remind="",
    )

    async def state() -> tuple[bool, bool]:
        (due,) = (await sql(env, agent(), ledger, plan, mode="delta"))["rows"]
        keys = {r["key"] for r in (await sql(env, owner_actor(OWNER), ledger, shown))["rows"]}
        return due["refresh"], key["key"] in keys

    assert await state() == (False, False)
    await asyncio.sleep(SNOOZE + 1)
    # The snooze has ended; nothing wrote since, so the stored focus still hides it.
    assert await state() == (True, False)
    await sql(env, agent(), ledger, refresh)
    assert await state() == (False, True)


# The live evaluator gives each document query 512 MB (rich_evaluation.py), and pages
# evaluate concurrently. DuckDB pins about 8 MiB per join input whatever the row
# count, so pages read the stored focus (refresh.json), not its dozens of joins:
# 0.2.13's Board page took 486 MB here and failed on a real board.
GATE_MEMORY_LIMIT = "150MB"
PDF_INPUT_MAX_BYTES = 20 * 1024 * 1024  # cognis/rendering/deliverables.py
# The defaults and each Board filter (its options come from a query).
FILTERS: list[dict[str, Any]] = [{}] + [
    {"board_view": view} for view in ("all", "moved", "unowned")
]
# The Areas page on a signal area, a request area and what no area takes.
FILTERS += [{"area": area} for area in ("operations", "asks", "other")]


async def assert_every_binding_fits_memory(
    env: Any, ledger: str, board: str, tmp_path: Path
) -> None:
    """Every row and content query of the document runs on a copy of the ledger with
    one thread and GATE_MEMORY_LIMIT, as the evaluator runs it with its own limit."""
    import duckdb

    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
        source = await get_artifact_lineage_head(db, ledger)
    await hydrate_deliverable_payload(head, env.store)
    content, _ = await env.store.async_load(source.namespace, source.object_id, source.filename)
    copy = tmp_path / "ledger.duckdb"
    copy.write_bytes(content)
    payload = head.rich_payload
    defaults = {
        name: param.get("default", "") for name, param in (payload.get("params") or {}).items()
    }
    # A choice without a default opens on its first option, such as the latest recap.
    with duckdb.connect() as connection:
        connection.execute(f"ATTACH '{copy}' AS ledger (READ_ONLY)")
        for name, param in payload["params"].items():
            options = param.get("options")
            if "default" not in param and isinstance(options, dict):
                defaults[name] = connection.execute(options["query"]).fetchone()[0]

    def queries(blocks: list[dict[str, Any]], path: str) -> Any:
        for n, block in enumerate(blocks):
            for key in ("rows", "content", "copy_text"):
                bound = block.get(key)
                if isinstance(bound, dict) and "query" in bound:
                    yield f"{path}[{n}]", bound["query"]
            yield from queries(block.get("blocks") or [], f"{path}[{n}].blocks")
            if block.get("type") == "accordion":
                yield from queries(block["items"], f"{path}[{n}].items")

    over = {}
    for p, page in enumerate(payload["pages"]):
        for path, query in queries(page["blocks"], f"$.pages[{p}].blocks"):
            for params in FILTERS:
                used = {k: v for k, v in {**defaults, **params}.items() if f"${k}" in query}
                connection = duckdb.connect(
                    config={
                        "threads": "1",
                        "memory_limit": GATE_MEMORY_LIMIT,
                        "temp_directory": str(tmp_path / "spill"),
                    }
                )
                try:
                    connection.execute(f"ATTACH '{copy}' AS ledger (READ_ONLY)")
                    connection.execute(query, used).fetchall()
                except duckdb.OutOfMemoryException as exc:
                    over[(path, json.dumps(params))] = str(exc)[:200]
                finally:
                    connection.close()
    assert not over, over


async def source_image(env: Any, name: str) -> str:
    """A PNG the person picked as a source's image, about as large as a service's
    icon (a 128 px PNG that does not compress, about 50 KB)."""
    import random
    from io import BytesIO

    from PIL import Image

    from cognis.core.artifact_revisions import ContentActor, write_artifact_document

    image = BytesIO()
    noise = random.Random(name).randbytes(128 * 128 * 3)
    Image.frombytes("RGB", (128, 128), noise).save(image, format="PNG")
    record, _ = await write_artifact_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=ContentActor(OWNER, None, None, None, human=True),
        content=image.getvalue(),
        filename=f"{name}.png",
        mime_type="image/png",
        kind="image",
        purpose="user_artifact",
    )
    return record.artifact_id


async def assert_every_page_evaluates(env: Any, board: str) -> list[dict[str, Any]]:
    """Every binding of every page evaluates for the owner, each page on its own as the
    live viewer opens it, with the defaults and with each Board filter, and the static
    copy (the PDF's input) of the whole board stays within its limit. Returns the rows
    every page showed."""
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
    await hydrate_deliverable_payload(head, env.store)
    service = data_service(env.factory)
    payload = head.rich_payload
    failed = {}
    rows: list[dict[str, Any]] = []
    for page in payload["pages"]:
        for params in FILTERS:
            result = await service.evaluate(
                head, params, page=page["id"], viewer_email=OWNER, last_good=False
            )
            failed |= {
                (page["id"], json.dumps(params), address): (block.status, block.diagnostic)
                for address, block in result.blocks.items()
                if block.status in {"failed", "unavailable"}
            }
            rows += [
                row
                for block in result.blocks.values()
                for row in (block.fields or {}).get("rows") or []
                if isinstance(row, dict)
            ]
    assert not failed, failed
    page = await prepare_deliverable_html(
        head, artifact_store=env.store, session_factory=env.factory, require_all=False
    )
    assert len(page.encode()) < PDF_INPUT_MAX_BYTES, len(page.encode())
    return rows


@pytest.mark.parametrize("bundled_release", RELEASES[-1:], indirect=True)
async def test_an_update_whose_merge_would_fail_warns_before_it_is_applied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=release_config(bundled_release))
        ledger = resources["ledger"]
        await full_sweep(env, ledger, bundled_release, times=False)
        state = "SELECT (SELECT count(*) FROM w.sweeps) AS sweeps, (SELECT count(*) FROM w.stage_items) AS staged, (SELECT count(*) FROM w.log) AS logged"
        before = (await sql(env, agent(), ledger, state))["rows"]

        async def plan_update() -> list[str]:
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
                        "config": gate_config(),
                    }
                ),
            )
            return plan.warnings

        # The bundled release's merge works on a copy and leaves the ledger as it was.
        monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", ROOT.parent)
        assert await plan_update() == []
        assert (await sql(env, agent(), ledger, state))["rows"] == before

        # The update's merge reads a column its views no longer have, as 0.2.7's did.
        broken = tmp_path / "broken" / "work-board"
        shutil.copytree(ROOT, broken)
        merge = json.loads((broken / "merge.json").read_text())
        merge.insert(1, "SELECT gone_column FROM w.staged_links WHERE sweep_id = $sweep")
        (broken / "merge.json").write_text(json.dumps(merge))
        monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", broken.parent)
        warnings = await plan_update()
        assert len(warnings) == 1, warnings
        assert "A sweep's merge on a copy of your data failed" in warnings[0]
        assert "BinderException" in warnings[0]
        assert (await sql(env, agent(), ledger, state))["rows"] == before

        # A merge that does not run to its end within the time limit (a busy host) is no
        # finding about the update: the plan notes it on the data, without a warning.
        merge[1] = "SELECT count(*) FROM range(1000000000000) t(x) WHERE x % 7 = 3"
        (broken / "merge.json").write_text(json.dumps(merge))
        runtime = env.factory.kw["info"]["rich_data_service"].runtime
        monkeypatch.setattr(runtime, "_write_timeout", 10.0)
        bundled_packages.cache_clear()
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        plan = await (await make_service(env)).create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": BOARD,
                    "configuration_id": configuration_id,
                    "action": "configure",
                    "config": gate_config(),
                }
            ),
        )
        assert plan.warnings == []
        (data,) = [op for op in plan.operations if op.kind == "duckdb_artifact"]
        assert "A sweep's merge could not be tried on a copy of your data" in data.summary
        assert "evaluation_timeout" in data.summary


@pytest.mark.parametrize("bundled_release", RELEASES, indirect=True)
async def test_a_real_shaped_board_of_each_earlier_release_updates_sweeps_curates_and_renders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
) -> None:
    assert len(RELEASES) >= 2, RELEASES
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=release_config(bundled_release))
        ledger = resources["ledger"]
        await full_sweep(env, ledger, bundled_release, times=False)
        await write_seed_by_hand(env, ledger)
        # A row staged again under the merged seed, which releases before 0.2.12 allowed.
        seed_id = GATE["seed_sweep"]["sweep_id"]
        restage = sql(env, agent(), ledger, STAGE, sweep=seed_id, rows=json.dumps(GATE["rows"][:1]))
        if "staged_sweep_merged" in (bundled_release / "guard.sql").read_text():
            with pytest.raises(AssertionError, match="staged_sweep_merged"):
                await restage
        else:
            await restage
        recorded = f"SELECT * FROM w.sweeps WHERE sweep_id = '{seed_id}'"
        seed_before = (await sql(env, agent(), ledger, recorded))["rows"]
        (counted,) = (await sql(env, agent(), ledger, "SELECT count(*) AS n FROM w.items"))["rows"]
        assert counted["n"] == len(GATE["rows"])

        await update(env, configuration_id, monkeypatch)
        # The update drops that row and keeps what the merged seed recorded.
        stale = f"SELECT count(*) AS n FROM w.stage_items WHERE sweep_id = '{seed_id}'"
        assert (await sql(env, agent(), ledger, stale))["rows"] == [{"n": 0}]
        # Columns the update adds (sweeps.abandoned in 0.2.10) are new, not changes.
        seed_after = (await sql(env, agent(), ledger, recorded))["rows"]
        assert [
            {k: v for k, v in row.items() if k in seed_before[0]} for row in seed_after
        ] == seed_before

        # A quick sweep stops before its merge; the full sweep reads every source.
        await open_sweep(env, ledger, ROOT, "quick")
        swept = await full_sweep(env, ledger, ROOT, times=True)
        # The next quick sweep stops too, and each one closes the one before it after
        # the good read: neither read anything, so no source has a gap.
        await open_sweep(env, ledger, ROOT, "quick")
        await open_sweep(env, ledger, ROOT, "quick")
        health = await sql(
            env,
            agent(),
            ledger,
            "SELECT source, ok_at IS NOT NULL AS ok, gap_since FROM w.source_health ORDER BY source",
        )
        assert health["rows"] == [
            {"source": s, "ok": True, "gap_since": None} for s in sorted(SOURCES)
        ]
        closed = "SELECT count(*) AS n FROM w.sweeps WHERE abandoned AND mode = 'quick'"
        assert (await sql(env, agent(), ledger, closed))["rows"] == [{"n": 2}]
        (after,) = (
            await sql(
                env, agent(), ledger, "SELECT count(*) AS n FROM w.items WHERE lane <> 'done'"
            )
        )["rows"]
        assert after["n"] == len(GATE["rows"]), swept
        result = await curate(env, ledger, swept["sweep_id"])
        assert result["rejected"] == 0, result
        (top,) = (
            await sql(
                env, agent(), ledger, "SELECT count(*) AS n FROM w.board_focus WHERE bucket = 'top'"
            )
        )["rows"]
        assert top["n"] == 3

        await assert_board_renders(env, resources["board"])


# A collector's row with its attributes and the source's times; `verified` is when the
# collector says it checked the row (agents write rounded times, some in the future).
STAGE_ATTRS = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, owner, "
    "waiting_on, last_verified_at, evidence_line, attrs, updated_at, last_activity_at) SELECT "
    "$sweep, r->>'source', r->>'key', r->>'source', r->>'kind', r->>'url', r->>'title', "
    "r->>'status', r->>'owner', r->>'waiting_on', coalesce(CAST(r->>'verified' AS TIMESTAMPTZ), "
    "now()), 'seen in the gate', r->'attrs', CAST(r->>'activity' AS TIMESTAMPTZ), "
    "CAST(r->>'activity' AS TIMESTAMPTZ) FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)"
)


def dated(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    return [{**r, "activity": (now - timedelta(days=r["activity_days"])).isoformat()} for r in rows]


async def staged_sweep(
    env: Any,
    ledger: str,
    rows: list[dict[str, Any]],
    *,
    reads: list[dict[str, Any]] | None = None,
    ok: list[str] = SOURCES,
    pages_left: dict[str, str] | None = None,
    mode: str = "full",
) -> str:
    """One sweep as the plan opens it (its `reads`) and the agent stages it: `ok` are
    the sources read without an error, `pages_left` the sources whose read stopped with
    pages left (their cursors)."""
    sweep_id = "sw_" + uuid4().hex
    open_sql = step_sql(ROOT, "open")
    params = {
        "sweep": sweep_id,
        "mode": mode,
        "sources": json.dumps(SOURCES),
        "key": None,
        "request": None,
        "run": mode,
        "reads": json.dumps(reads or []),
    }
    await sql(env, agent(), ledger, open_sql, **used(open_sql, params))
    await sql(env, agent(), ledger, STAGE_ATTRS, sweep=sweep_id, rows=json.dumps(dated(rows)))
    statements = [f"INSERT INTO w.stage_status VALUES ($sweep, '{s}', true, NULL)" for s in ok]
    statements += [
        f"INSERT INTO w.stage_cursors VALUES ($sweep, '{s}', '{c}')"
        for s, c in (pages_left or {}).items()
    ]
    await sql(env, agent(), ledger, statements, sweep=sweep_id)
    return sweep_id


async def gate_sweep(env: Any, ledger: str, rows: list[dict[str, Any]], **read: Any) -> str:
    """A staged sweep (staged_sweep) and its merge."""
    sweep_id = await staged_sweep(env, ledger, rows, **read)
    merge = refreshing(json.loads((ROOT / "merge.json").read_text()))
    await sql(env, agent(), ledger, merge, sweep=sweep_id)
    return sweep_id


def full_reads(*sources: str) -> list[dict[str, Any]]:
    return [{"id": s, "cursor": None, "since": None, "read": "full", "rev": None} for s in sources]


async def links_by_key(env: Any, ledger: str) -> dict[str, dict[str, Any]]:
    rows = await read_all(
        env,
        ledger,
        "SELECT k.key, k.state, CAST(k.attrs AS VARCHAR) AS attrs, k.fingerprint, i.lane "
        "FROM w.links k JOIN w.items i ON i.id = k.item_id ORDER BY k.key",
    )
    return {r["key"]: r for r in rows}


async def test_collected_attributes_are_stored_and_updated_on_every_sweep(tmp_path: Path) -> None:
    """Attributes a skill collector stages persist on new and on known items, also when
    the agent quoted the object or dated its check in the future; a tracked attribute
    makes a change, and attributes the merge cannot store show in the sweep's checks."""
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

    def change(n: int, attrs: Any, verified: str | None = None) -> dict[str, Any]:
        return {
            "source": "tracker", "key": f"tracker:app#9{n}", "kind": "pr",
            "status": "waiting_review", "title": f"Change 9{n}",
            "url": f"https://example.org/app/9{n}", "owner": "person", "waiting_on": "dana",
            "activity_days": 1, "attrs": attrs, "verified": verified,
        }  # fmt: skip

    first = {"ci": "pending", "board_status": "In progress", "repo": "app"}
    second = {"ci": "failing", "board_status": "In review", "repo": "app"}
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        await gate_sweep(
            env,
            ledger,
            GATE["rows"]
            + [
                change(1, first, verified=later),
                change(2, json.dumps({"board_status": "Ready"})),
                change(3, {"repo": "app"}),
            ],
        )
        links = await links_by_key(env, ledger)
        assert json.loads(links["tracker:app#91"]["attrs"]) == first
        assert json.loads(links["tracker:app#92"]["attrs"]) == {"board_status": "Ready"}
        assert json.loads(links["tracker:app#93"]["attrs"]) == {"repo": "app"}

        sweep_id = await gate_sweep(
            env,
            ledger,
            GATE["rows"]
            + [
                change(1, second),
                change(2, json.dumps({"board_status": "In review"})),
                change(3, {"repo": "app", "base": "main"}),
                change(4, [1, 2]),
            ],
        )
        again = await links_by_key(env, ledger)
        assert json.loads(again["tracker:app#91"]["attrs"]) == second
        assert json.loads(again["tracker:app#92"]["attrs"]) == {"board_status": "In review"}
        assert json.loads(again["tracker:app#93"]["attrs"]) == {"repo": "app", "base": "main"}
        # CI and the board status are part of the change; another attribute is not.
        assert again["tracker:app#91"]["fingerprint"] != links["tracker:app#91"]["fingerprint"]
        assert again["tracker:app#92"]["fingerprint"] != links["tracker:app#92"]["fingerprint"]
        assert again["tracker:app#93"]["fingerprint"] == links["tracker:app#93"]["fingerprint"]
        columns = await read_all(
            env,
            ledger,
            "SELECT id, board_column FROM w.kanban WHERE id LIKE 'tracker:app#9%' ORDER BY id",
        )
        assert {r["id"]: r["board_column"] for r in columns}["tracker:app#91"] == "in_review"
        (checks,) = (
            await sql(
                env,
                agent(),
                ledger,
                f"SELECT CAST(checks AS VARCHAR) AS c FROM w.sweeps WHERE sweep_id = '{sweep_id}'",
            )
        )["rows"]
        dropped = [c for c in json.loads(checks["c"]) if c["check"] == "attrs_dropped"]
        assert dropped == [
            {"check": "attrs_dropped", "source": "tracker", "count": 1, "keys": ["tracker:app#94"]}
        ]
        await assert_every_page_evaluates(env, resources["board"])


# The reference workload's CPU time on the idle host the budgets were measured on.
REFERENCE_SECONDS = 0.125


def reference_seconds() -> float:
    """CPU time of a fixed DuckDB workload that, like the merge, mostly plans queries."""
    ctes = ", ".join(
        f"c{n} AS (SELECT i, i % {n + 2} AS k, count(*) OVER (PARTITION BY i % {n + 2}) AS n "
        "FROM range(50) t(i))"
        for n in range(12)
    )
    joins = " ".join(f"JOIN c{n} USING (i)" for n in range(1, 12))
    started = time.process_time()
    with duckdb.connect(config={"threads": 1}) as db:
        for _ in range(8):
            db.execute(f"WITH {ctes} SELECT count(*) FROM c0 {joins}").fetchall()
    return time.process_time() - started


# CPU seconds one data job may take where the reference takes REFERENCE_SECONDS, copying
# the ledger and the guard included: half of what even a page's job gets (5 seconds), so
# far below half of a write's own limit (20 seconds) also on a host several times slower.
JOB_SECONDS = 2.5
MERGE_SECONDS = 2.0


def job_seconds(job: dict[str, Any], directory: Path) -> float:
    """A data job's CPU time in this process, in seconds of the reference host. A busy
    host stretches CPU time too, so a job counts in units of a reference workload timed
    around it."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir()
    before = reference_seconds()
    started = time.process_time()
    data_sql({**job, "directory": str(directory)})
    spent = time.process_time() - started
    return spent / ((before + reference_seconds()) / 2 / REFERENCE_SECONDS)


async def test_every_data_job_on_a_grown_ledger_fits_half_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every data job of a full sweep, of running approved actions and of an app update
    keeps its cost on a ledger the size of a real one after weeks of sweeps, with a
    thousand facts for the recaps. The jobs run as the board runs them, each on the data
    the one before left, then each recorded job is timed alone (``job_seconds``)."""
    jobs: dict[str, dict[str, Any]] = {}
    name: str | None = None
    execute = EvaluationRuntime._execute

    async def recorded(self: Any, job: dict[str, Any], **kwargs: Any) -> Any:
        if name is not None and job.get("operation") == "data_sql":
            # An update's plan and apply run several jobs; each is timed.
            key = name if name not in jobs else f"{name} {len(jobs)}"
            (source,) = job["sources"].values()
            copy = tmp_path / f"job-{len(jobs)}.duckdb"
            shutil.copyfile(source["path"], copy)
            jobs[key] = {**job, "sources": {"w": {**source, "path": str(copy)}}}
        return await execute(self, job, **kwargs)

    async with package_env(tmp_path) as env:
        await seed_project(env)
        config = actions_config()
        source = config["sources"][0]["id"]
        config["sources"][0]["activity"] = {"what": "what the person did", "performer": "me"}
        for entry in config["sources"]:
            entry["conversations"] = False
        configuration_id, resources = await set_up(env, cfg=config)
        ledger = resources["ledger"]
        rows = [{**r, "attrs": {"number": n, "state": "open"}} for n, r in enumerate(GATE["rows"])]
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        await sql(
            env,
            agent(),
            ledger,
            [
                "INSERT INTO w.sweeps (sweep_id, mode, sources, started_at, finished_at, coverage, "
                "gaps, new, changed, retired, run) SELECT 'sw_old_' || n, 'full', "
                "CAST($sources AS JSON), now() - n * INTERVAL 1 HOUR, now() - n * INTERVAL 1 HOUR, "
                "CAST($sources AS JSON), '[]', 0, 1, 0, 'full' FROM range(1, 331) t(n)",
                "INSERT INTO w.log SELECT now() - n * INTERVAL 1 DAY, i.id, current_actor(), "
                "'changed', 'waiting -> watch · ' || n FROM w.items i, range(1, 26) t(n)",
                'INSERT INTO w.acts (key, "at", day, who, verb, object, title, line, url, source, recorded_at) '
                "SELECT 'gate:' || n || '|finished|me', now() - INTERVAL (n // 25 + 1) DAY, "
                "CAST(now() - INTERVAL (n // 25 + 1) DAY AS DATE), 'me', 'finished', 'gate:' || n, "
                "'Synthetic work ' || n, 'What came of it, in one line of usual length', "
                "'https://example.org/' || n, $source, now() FROM range(1000) t(n)",
            ],
            sources=json.dumps(SOURCES),
            source=source,
        )
        monkeypatch.setattr(EvaluationRuntime, "_execute", recorded)

        async def run(job: str, statements: str | list[str], **params: Any) -> list[dict[str, Any]]:
            nonlocal name
            name = job
            try:
                result = await sql(env, agent(), ledger, statements, **params)
                # A write that changed nothing returns no rows.
                return result.get("rows", [])
            finally:
                name = None

        def asset(file: str) -> list[str]:
            return json.loads((ROOT / f"{file}.json").read_text())

        async def approvals() -> dict[str, Any]:
            return (
                await read_all(
                    env,
                    ledger,
                    "SELECT max(value) FILTER (WHERE key = 'authorize') AS authorize, "
                    "max(value) FILTER (WHERE key = 'targets') AS targets FROM w.meta",
                )
            )[0]

        await run("plan", (ROOT / "plan.sql").read_text(), mode="full")
        changed = [{**r, "attrs": {**r["attrs"], "state": "changed"}} for r in rows]
        # Opening the sweep and staging its rows.
        name = "stage"
        sweep_id = await staged_sweep(env, ledger, changed, reads=full_reads(*SOURCES))
        name = None
        await run("merge", asset("merge"), sweep=sweep_id)
        await run("refresh", asset("refresh"))
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.proposals (id, origin, created_at, state) "
            "VALUES ('sweep:' || $sweep, 'sweep', now(), 'open')",
            sweep=sweep_id,
        )
        await run("settle", asset("settle"), id="sweep:" + sweep_id, **await approvals())
        (opened,) = await run("curate_open", step_sql(ROOT, "curate_open"), sweep=sweep_id)
        judged = await read_all(env, ledger, "SELECT id FROM w.curate_input")
        assert opened["items"] == len(judged) > 50
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, why) "
            "SELECT $sweep, id, 'watch', 'Not your move' FROM w.curate_input",
            sweep=sweep_id,
        )
        await run("curated", asset("curated"), sweep=sweep_id, top_n="3")
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.act_stage_reads (sweep_id, source, part, from_day, to_day, complete, "
            "rows_read) SELECT $sweep, $source, 'all', history_from, today - 1, true, 40 "
            "FROM w.recap_settings",
            sweep=sweep_id,
            source=source,
        )
        await run("acts", asset("acts"), sweep=sweep_id)
        (opened,) = await run("recap_open", asset("recap_open"), sweep=sweep_id)
        due = json.loads(opened["periods"])
        assert {p["period"] for p in due} == {"day", "week", "month"}, due
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.recap_stage (sweep_id, period, starts_on, n, section, topic, text, "
            "evidence) SELECT $sweep, f.period, f.starts_on, f.n, CASE f.period WHEN 'day' THEN "
            "'done' WHEN 'week' THEN 'topic' ELSE 'outcome' END, NULL, 'I finished ' || f.title "
            "|| '.', json_array(f.key) FROM w.recap_facts f WHERE f.n <= 7",
            sweep=sweep_id,
        )
        (written,) = await run("recaps", asset("recaps"), sweep=sweep_id)
        assert written["written"] == len(due)
        actions = approved_actions(GATE["rows"])
        await add_work(env, ledger, actions)
        board = [kind for kind, (target, _) in actions.items() if target == "board"]
        (due,) = await run("apply_plan", step_sql(ROOT, "plan", "board_apply.json"))
        assert due["due"] == len(board)
        (applied,) = await run("apply", asset("apply"), **await approvals())
        assert applied == {"done": len(board), "failed": 0}
        for kind, (target, _) in actions.items():
            if kind not in board:
                (claimed,) = await run("claim", asset("claim"), target=target, **await approvals())
                assert claimed["kind"] == kind
        # An update that migrates the ledger: its plan tries the steps and a merge on a
        # copy, then apply runs the steps.
        await sql(
            env,
            agent(),
            ledger,
            "UPDATE w.meta SET value = 'before' WHERE key = 'migrate_digest'",
        )
        name = "update"
        service = await make_service(env)
        plan = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": BOARD,
                    "configuration_id": configuration_id,
                    "action": "configure",
                    "config": config,
                }
            ),
        )
        assert plan.warnings == [], plan.warnings
        applied = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
        assert applied.status == "applied", applied
        name = None

    assert len([key for key in jobs if key.startswith("stage")]) == 3
    updates = [job for key, job in jobs.items() if key.startswith("update")]
    assert any("migrate_digest" in json.dumps(job) and job.get("commit") for job in updates)
    spent: dict[str, float] = {}
    for number, (key, job) in enumerate(jobs.items()):
        limit = MERGE_SECONDS if key == "merge" else JOB_SECONDS
        # Only load makes one try slower than another, so the fastest of three counts.
        for _ in range(3):
            directory = tmp_path / f"run-{number}"
            spent[key] = min(spent.get(key, 1e9), job_seconds(job, directory))
            if spent[key] < limit:
                break
        if key == "merge":
            # What the timed write published: every row merged and the sweep finished.
            with duckdb.connect(str(directory / "output-0"), read_only=True) as merged:
                states = dict(merged.execute("SELECT key, attrs->>'state' FROM links").fetchall())
                (finished,) = merged.execute(
                    "SELECT finished_at IS NOT NULL FROM sweeps WHERE sweep_id = ?", [sweep_id]
                ).fetchone()
            assert states == {r["key"]: "changed" for r in rows}
            assert finished
    print({key: round(seconds, 2) for key, seconds in spent.items()})
    over = {
        key: seconds
        for key, seconds in spent.items()
        if seconds >= (MERGE_SECONDS if key == "merge" else JOB_SECONDS)
    }
    assert not over, spent


async def test_a_complete_read_retires_what_its_source_no_longer_has(tmp_path: Path) -> None:
    """A full read of a source closes its open items it did not see, a renamed note's
    old key too; a failed read and a source set not to retire close nothing, and an item
    that comes back reopens."""
    rows = GATE["rows"]
    alert = next(r for r in rows if r["source"] == "ops")
    change = next(r for r in rows if r["kind"] == "pr")
    note = next(r for r in rows if r["source"] == "notes")
    mail = next(r for r in rows if r["source"] == "mail")
    chat = next(r for r in rows if r["source"] == "chat")
    renamed = {**note, "key": note["key"] + "-renamed"}
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = gate_config()
        for source in cfg["sources"]:
            if source["id"] == "chat":
                source["retire_unseen"] = False
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, rows)
        missing = {alert["key"], change["key"], note["key"], mail["key"], chat["key"]}
        seen = [r for r in rows if r["key"] not in missing] + [renamed]
        # Mail failed; chat is read in full but keeps what it did not see.
        reads = full_reads("tracker", "ops", "notes", "mail", "chat")
        await gate_sweep(env, ledger, seen, reads=reads, ok=["tracker", "ops", "notes", "chat"])
        links = await links_by_key(env, ledger)
        for key in (alert["key"], change["key"], note["key"]):
            assert (links[key]["state"], links[key]["lane"]) == ("gone", "done"), key
        for key in (mail["key"], chat["key"], renamed["key"]):
            assert links[key]["state"] != "gone" and links[key]["lane"] != "done", key
        retired = await read_all(
            env, ledger, "SELECT key FROM w.log WHERE kind = 'retired' ORDER BY key"
        )
        assert {r["key"] for r in retired} >= {alert["key"], change["key"], note["key"]}
        # Closed as gone is not finished work: the Board page leaves it out.
        board = await read_all(env, ledger, "SELECT id FROM w.kanban ORDER BY id")
        assert note["key"] not in {r["id"] for r in board}
        assert renamed["key"] in {r["id"] for r in board}

        await gate_sweep(env, ledger, seen + [change], reads=full_reads("tracker"), ok=["tracker"])
        back = await links_by_key(env, ledger)
        assert back[change["key"]]["state"] == change["status"]
        assert back[change["key"]]["lane"] != "done"
        await assert_every_page_evaluates(env, resources["board"])


async def test_a_full_read_that_misses_many_items_closes_them_only_when_the_next_one_agrees(
    tmp_path: Path,
) -> None:
    """A read that reports itself complete and still misses a third of a source's open items
    closes none of them, a small source's included; the next full read that misses them too
    does. Two missing items, and any number after the source is asked for something else,
    close at once."""
    rows = GATE["rows"]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        everything = full_reads("tracker", "ops", "notes", "mail", "chat")
        await gate_sweep(env, ledger, rows, reads=everything)
        links = await links_by_key(env, ledger)
        opened: dict[str, list[str]] = {}
        for row in rows:
            if links[row["key"]]["lane"] != "done":
                opened.setdefault(row["source"], []).append(row["key"])
        third = opened["tracker"][: len(opened["tracker"]) // 3]
        small, two = opened["chat"][:3], opened["mail"][:2]
        assert len(third) > 5

        async def read(
            lost: list[str], reads: list[dict[str, Any]] = everything
        ) -> tuple[set[str], dict[str, int]]:
            """The closed ones among all lost items, and how many each source's read missed."""
            sweep_id = await gate_sweep(
                env, ledger, [r for r in rows if r["key"] not in lost], reads=reads
            )
            (sweep,) = await read_all(
                env,
                ledger,
                f"SELECT CAST(checks AS VARCHAR) AS c FROM w.sweeps WHERE sweep_id = '{sweep_id}'",
            )
            states = await links_by_key(env, ledger)
            return {k for k in links if states[k]["state"] == "gone"}, {
                c["source"]: c["count"]
                for c in json.loads(sweep["c"])
                if c["check"] == "many_missing"
            }

        assert await read([*third, *small, *two]) == (
            set(two),
            {"tracker": len(third), "chat": 3},
        )
        log = await read_all(env, ledger, "SELECT text FROM w.log WHERE kind = 'gap'")
        assert any(
            r["text"].startswith(f"tracker: the full read did not find {len(third)} open items")
            for r in log
        )
        # The next full read finds one of them again and misses the rest too.
        assert await read([*third[1:], *small, *two]) == ({*two, *third[1:], *small}, {})

        # A source asked for something else says nothing about a poor read.
        await read([])
        narrowed = [{**r, "scope": "narrower"} for r in everything]
        before = [{**r, "scope": "as before"} for r in everything]
        await read([], before)
        assert await read(third, narrowed) == (set(third), {})


async def test_a_poor_full_read_is_noticed_beside_older_gaps_and_quiet_sweeps(
    tmp_path: Path,
) -> None:
    tracker = [r for r in GATE["rows"] if r["source"] == "tracker"]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]

        def scoped(scope: str) -> list[dict[str, Any]]:
            return [{**r, "scope": scope} for r in full_reads("tracker")]

        async def gone() -> set[str]:
            links = await links_by_key(env, ledger)
            return {k for k, link in links.items() if link["state"] == "gone"}

        async def poor(lost: list[str], scope: str) -> None:
            rows = [r for r in tracker if r["key"] not in lost]
            await gate_sweep(env, ledger, rows, reads=scoped(scope), ok=["tracker"])

        await gate_sweep(env, ledger, tracker, reads=scoped("old"), ok=["tracker"])
        links = await links_by_key(env, ledger)
        opened = [r["key"] for r in tracker if links[r["key"]]["lane"] != "done"]

        # A quick sweep finished the first full read of the new scope and found nothing
        # new. Days later that is still the scope a full read is compared with.
        await gate_sweep(env, ledger, tracker, reads=scoped("new"), mode="delta")
        await sql(
            env,
            agent(),
            ledger,
            "UPDATE w.sweeps SET started_at = started_at - INTERVAL 5 DAY, "
            "finished_at = finished_at - INTERVAL 5 DAY",
        )
        await gate_sweep(env, ledger, [], reads=[], mode="delta")
        half = opened[: len(opened) // 2]
        await poor(half, "new")
        assert await gone() == set()

        # The next read misses half of those again, and three it had found: only the
        # former are confirmed.
        again, new = half[: len(half) // 2], opened[-3:]
        await poor([*again, *new], "new")
        assert await gone() == set(again)


async def test_a_paged_read_retires_only_what_none_of_its_pages_saw(tmp_path: Path) -> None:
    tracker = [r for r in GATE["rows"] if r["source"] == "tracker"]
    first_page, second_page, unseen = tracker[:24], tracker[24:48], tracker[48:]
    assert unseen
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, GATE["rows"])
        await gate_sweep(
            env,
            ledger,
            first_page,
            reads=full_reads("tracker"),
            ok=["tracker"],
            pages_left={"tracker": "page-2"},
        )
        states = await links_by_key(env, ledger)
        assert all(states[r["key"]]["state"] != "gone" for r in tracker)

        (cursor,) = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT CAST(updated_at AS VARCHAR) AS rev FROM w.cursors WHERE source = 'tracker'",
            )
        )["rows"]
        reads = [
            {
                "id": "tracker",
                "cursor": "page-2",
                "since": None,
                "read": "full",
                "rev": cursor["rev"],
            }
        ]
        await gate_sweep(env, ledger, second_page, reads=reads, ok=["tracker"])
        states = await links_by_key(env, ledger)
        assert all(states[r["key"]]["state"] != "gone" for r in first_page + second_page)
        assert all(states[r["key"]]["lane"] == "done" for r in unseen)
        assert any(states[r["key"]]["state"] == "gone" for r in unseen)


async def test_updates_expire_after_the_configured_days(tmp_path: Path) -> None:
    def release(n: int, days: int) -> dict[str, Any]:
        return {
            "source": "tracker", "key": f"tracker:app/releases#{n}", "kind": "release",
            "status": "published", "title": f"Release {n}",
            "url": f"https://example.org/app/releases/{n}", "owner": "dana", "waiting_on": None,
            "activity_days": days,
        }  # fmt: skip

    cfg = gate_config()
    cfg["curation"] = {**cfg.get("curation", {}), "update_expire_days": 3}
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        rows = GATE["rows"] + [release(1, 5), release(2, 2)]
        # Only a full read of the update's source closes it.
        delta = [{"id": "tracker", "cursor": None, "since": None, "read": "delta", "rev": None}]
        await gate_sweep(env, ledger, rows, reads=delta)
        assert (await links_by_key(env, ledger))["tracker:app/releases#1"]["state"] == "published"
        # Five days is within the default week but past the board's three days.
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        links = await links_by_key(env, ledger)
        assert links["tracker:app/releases#1"]["state"] == "expired"
        assert links["tracker:app/releases#1"]["lane"] == "done"
        assert links["tracker:app/releases#2"]["state"] == "published"
        assert links["tracker:app/releases#2"]["lane"] != "done"
        # Read again, the old update stays expired.
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        again = await links_by_key(env, ledger)
        assert again["tracker:app/releases#1"]["state"] == "expired"
        assert again["tracker:app/releases#2"]["state"] == "published"
        await assert_every_page_evaluates(env, resources["board"])


def duplicate_rows() -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Notes and mail rows that are one piece of work each, as real boards collect them:
    a visit four times (notes under old and new headings and a mail), a note about a
    person and one about the network twice each, and a reply twice; with the merges a
    board agent judges."""

    def row(source: str, key: str, status: str, title: str, waiting_on: str | None) -> dict:
        return {
            "source": source, "key": key, "kind": "ask", "status": status, "title": title,
            "url": f"https://example.org/{key}", "owner": "person", "waiting_on": waiting_on,
            "activity_days": 2,
        }  # fmt: skip

    rows = [
        row(
            "notes", "notes:visit-date", "waiting_reply", "Confirm the visit date with Dana", "dana"
        ),
        row(
            "notes", "notes:visit-trip", "waiting_reply", "Visit: date and place with Dana", "dana"
        ),
        row("notes", "notes:visit-3", "waiting_reply", "Dana to confirm the visit", "dana"),
        row("mail", "mail:visit-4", "waiting_reply", "Re: visit in January", "dana"),
        row("notes", "notes:erin-1", "unanswered", "Reply to Erin on the export", "person"),
        row("notes", "notes:erin-2", "unanswered", "Answer Erin about the export", "person"),
        row("notes", "notes:network-1", "unanswered", "Confirm the address plan with Finn", None),
        row("notes", "notes:network-2", "unanswered", "Address plan: confirm with Finn", None),
        row("mail", "mail:reply-1", "waiting_reply", "Re: site access", "gale"),
        row("mail", "mail:reply-2", "waiting_reply", "Re: Re: site access", "gale"),
    ]
    merges = {
        "notes:visit-trip": "notes:visit-date",
        "notes:visit-3": "notes:visit-date",
        "mail:visit-4": "notes:visit-date",
        "notes:erin-2": "notes:erin-1",
        "notes:network-2": "notes:network-1",
        "mail:reply-2": "mail:reply-1",
    }
    return rows, merges


async def curate_merges(
    env: Any, ledger: str, sweep_id: str, merges: dict[str, str]
) -> dict[str, str]:
    """Judge the open board with these merges (key to kept key); returns item ids by key."""
    ids = {
        r["key"]: r["item_id"]
        for r in await read_all(env, ledger, "SELECT key, item_id FROM w.links ORDER BY key")
    }
    await curate_open(env, ledger, sweep_id)
    judged = await read_all(env, ledger, "SELECT id, lane FROM w.curate_input ORDER BY id")
    into = {ids[dup]: ids[keep] for dup, keep in merges.items()}
    staged = [
        {
            "item_id": r["id"],
            "verdict": "waiting" if r["lane"] == "waiting" else "watch",
            "why": "Same work as another item" if r["id"] in into else "Not your move",
            "merge_into": into.get(r["id"]),
        }
        for r in judged
    ]
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step, rank, top, "
        "priority, merge_into) SELECT $sweep, r->>'item_id', r->>'verdict', NULL, r->>'why', NULL, "
        "NULL, NULL, 'low', r->>'merge_into' FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r)",
        sweep=sweep_id,
        rows=json.dumps(staged),
    )
    curated = refreshing(json.loads((ROOT / "curated.json").read_text()))
    result = (await sql(env, agent(), ledger, curated, sweep=sweep_id, top_n="3"))["rows"][0]
    assert result["rejected"] == 0, result
    return ids


async def test_duplicates_the_curation_merges_show_once_on_every_page(tmp_path: Path) -> None:
    rows, merges = duplicate_rows()
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        sweep_id = await gate_sweep(env, ledger, GATE["rows"] + rows)
        ids = await curate_merges(env, ledger, sweep_id, merges)

        kept = sorted({ids[k] for k in merges.values()})
        shown = [ids[r["key"]] for r in rows]
        # Today and the Board page each show the kept item and none it took in.
        for view, visible in (
            ("board_focus", "bucket NOT IN ('hidden', 'update')"),
            ("kanban", "true"),
        ):
            listed = await read_all(
                env, ledger, f"SELECT id FROM w.{view} WHERE {visible} ORDER BY id"
            )
            on_page = {r["id"] for r in listed} & set(shown)
            assert sorted(on_page) == kept, (view, sorted(on_page))
        await assert_every_page_evaluates(env, resources["board"])


async def test_a_merged_item_comes_back_when_the_item_it_merged_into_is_gone(
    tmp_path: Path,
) -> None:
    """A renamed heading retires the key the other duplicates merged into: the work stays
    on the board under its new key, and the duplicates are judged again. Two items the
    curation merged into each other never both disappear, and two updates are one story."""
    rows, merges = duplicate_rows()
    releases = [
        {
            "source": "tracker", "key": f"tracker:app/releases#{n}", "kind": "release",
            "status": "published", "title": f"Release {n}",
            "url": f"https://example.org/app/releases/{n}", "owner": "dana", "waiting_on": None,
            "activity_days": 0,
        }
        for n in (1, 2)
    ]  # fmt: skip
    rows += releases
    old = next(r for r in rows if r["key"] == "notes:visit-date")
    renamed = {**old, "key": "notes:visit-january", "url": "https://example.org/visit-january"}
    visit = {k for k, kept in merges.items() if kept == old["key"]}

    async def shown(env: Any, ledger: str, view: str, visible: str) -> set[str]:
        listed = await read_all(
            env,
            ledger,
            "SELECT l.key FROM w.links l WHERE l.item_id IN "
            f"(SELECT id FROM w.{view} WHERE {visible}) ORDER BY l.key",
        )
        return {r["key"] for r in listed}

    pages = (("board_focus", "bucket NOT IN ('hidden', 'update')"), ("kanban", "true"))
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        sweep_id = await gate_sweep(env, ledger, GATE["rows"] + rows)
        await curate_merges(env, ledger, sweep_id, merges)

        # The note's heading is renamed: its old key is gone, its new one is not judged yet.
        seen = [r for r in GATE["rows"] + rows if r is not old] + [renamed]
        sweep_id = await gate_sweep(env, ledger, seen, reads=full_reads(*SOURCES))
        for view, visible in pages:
            on_page = await shown(env, ledger, view, visible)
            assert on_page >= visit | {renamed["key"]}, view
            assert old["key"] not in on_page, view
        again = await shown(env, ledger, "curate_input", "NOT curated")
        assert again >= visit | {renamed["key"]}
        assert "mail:reply-2" not in again  # its merge still holds

        # The next curation folds them into the new key, and they stay folded.
        merges = {k: renamed["key"] if kept == old["key"] else kept for k, kept in merges.items()}
        await curate_merges(env, ledger, sweep_id, merges)
        for view, visible in pages:
            assert (await shown(env, ledger, view, visible)) & (visit | {renamed["key"]}) == {
                renamed["key"]
            }, view

        # Each merged into the other: one of the two stays.
        sweep_id = await gate_sweep(env, ledger, seen, reads=full_reads(*SOURCES))
        await curate_merges(
            env,
            ledger,
            sweep_id,
            {
                **merges,
                "mail:reply-1": "mail:reply-2",
                releases[0]["key"]: releases[1]["key"],
                releases[1]["key"]: releases[0]["key"],
            },
        )
        for view, visible in pages:
            pair = (await shown(env, ledger, view, visible)) & {"mail:reply-1", "mail:reply-2"}
            assert len(pair) == 1, (view, pair)
        stories = await read_all(
            env,
            ledger,
            "SELECT id, story_count FROM w.updates WHERE title LIKE 'Release %' ORDER BY id",
        )
        assert [s["story_count"] for s in stories] == [2]
        await assert_every_page_evaluates(env, resources["board"])


def test_a_merge_lapses_only_while_nobody_finished_the_kept_item() -> None:
    db = duckdb.connect()
    db.execute("ATTACH ':memory:' AS w")
    db.execute("USE w")
    db.execute(
        "CREATE TABLE items (id TEXT, lane TEXT, fingerprint TEXT, person_state TEXT, "
        "person_fingerprint TEXT);"
        "CREATE TABLE links (item_id TEXT, state TEXT);"
        "CREATE TABLE curation (item_id TEXT, fingerprint TEXT, merge_into TEXT, curated_at TIMESTAMPTZ)"
    )
    view = (ROOT / "focus.sql").read_text().split("CREATE OR REPLACE VIEW w.merges AS")[1]
    db.execute("CREATE VIEW w.merges AS" + view.split(";")[0])
    # Judged on day 5. (The kept item's lane, link states, person state and the state that
    # finished; the state it was last judged in, and the day a judgement merged it back into
    # this one) and whether the merge lapses.
    cases: dict[str, tuple[tuple[Any, ...], bool]] = {
        "open": (("waiting", ["open"], None, None, None, None), False),
        "gone": (("done", ["gone"], None, None, None, None), True),
        "finished in one source, gone from another": (
            ("done", ["gone", "merged"], None, None, None, None), False,
        ),
        "finished by the person, then gone": (("done", ["gone"], "done", "old", "old", None), False),
        "finished once, reopened, merged into, then gone": (
            ("done", ["gone"], "done", "old", "reopened", None), True,
        ),
        "merged back later, in a state since changed": (
            ("waiting", ["open"], None, None, "old", 6), False,
        ),
        "merged back later": (("waiting", ["open"], None, None, "now", 6), True),
        "merged back earlier": (("waiting", ["open"], None, None, "now", 4), False),
        "finished by the person, then merged back": (
            ("waiting", ["open"], "done", "now", "now", 7), False,
        ),
        "dropped by the person, then merged back": (
            ("waiting", ["open"], "dropped", "old", "now", 7), False,
        ),
    }  # fmt: skip
    for name, ((lane, states, person, finished, judged, back), _) in cases.items():
        kept = f"kept: {name}"
        db.execute("INSERT INTO items VALUES (?, ?, 'now', ?, ?)", [kept, lane, person, finished])
        db.executemany("INSERT INTO links VALUES (?, ?)", [[kept, s] for s in states])
        db.execute("INSERT INTO curation VALUES (?, 'a', ?, DATE '2026-01-01' + 5)", [name, kept])
        if judged is not None:
            db.execute(
                "INSERT INTO curation VALUES (?, ?, ?, DATE '2026-01-01' + ?::INTEGER)",
                [kept, judged, name if back else None, back or 5],
            )
    lapsed = dict(
        db.execute("SELECT item_id, lapsed FROM merges WHERE item_id NOT LIKE 'kept:%'").fetchall()
    )
    assert lapsed == {name: expected for name, (_, expected) in cases.items()}


def action_sql(name: str, release: Path = ROOT) -> list[str]:
    """A board action's SQL as the setup publishes it, in English."""
    labels = json.loads((release / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{[qt]:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (release / "board.rich.json").read_text(),
    )
    actions = json.loads(raw.replace("${timezone}", "UTC"))["actions"]
    return actions[name]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]


async def act(env: Any, ledger: str, name: str, key: str, **inputs: Any) -> dict[str, Any]:
    """The person runs a board action; returns the inputs of its undo."""
    result = await sql(env, owner_actor(OWNER), ledger, action_sql(name), key=key, **inputs)
    return (result["rows"] or [{}])[0]


async def page_rows(env: Any, board: str, page: str) -> dict[str, dict[str, Any]]:
    """The rows one page shows, by key."""
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, board)
    await hydrate_deliverable_payload(head, env.store)
    result = await data_service(env.factory).evaluate(
        head, {}, page=page, viewer_email=OWNER, last_good=False
    )
    return {
        row["key"]: row
        for block in result.blocks.values()
        for row in (block.fields or {}).get("rows") or []
        if isinstance(row, dict) and row.get("key")
    }


async def test_a_hand_entered_item_its_source_no_longer_has_stays_open(tmp_path: Path) -> None:
    """A complete read that does not find a `manual:` item keeps it in its lane and says so;
    a source row that reports it finished closes it."""
    rows = GATE["rows"]
    manual = next(r for r in rows if r["key"] == "manual:m1")
    rest = [r for r in rows if r is not manual]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, rows)
        for _ in range(2):
            await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
            link = (await links_by_key(env, ledger))[manual["key"]]
            assert (link["state"], link["lane"]) == ("waiting_reply", "waiting")
        shown = [
            r
            for r in await assert_every_page_evaluates(env, resources["board"])
            if r.get("key") == manual["key"] and "f_fresh" in r
        ]
        assert shown
        assert all("missing" in json.loads(r["f_fresh"]) for r in shown), shown
        assert any("Not found in its source" in (r.get("note") or "") for r in shown), shown

        # Found again: nothing is missing. Reported finished: closed.
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        found = "SELECT count(*) AS n FROM w.links WHERE missing_since IS NOT NULL"
        assert await read_all(env, ledger, found) == [{"n": 0}]
        answered = {**manual, "status": "answered"}
        await gate_sweep(env, ledger, [*rest, answered], reads=full_reads(*SOURCES))
        link = (await links_by_key(env, ledger))[manual["key"]]
        assert (link["state"], link["lane"]) == ("answered", "done")


async def test_a_reopened_item_stays_open_until_its_source_has_it_again(tmp_path: Path) -> None:
    rows = GATE["rows"]
    change = next(r for r in rows if r["status"] == "waiting_review")
    key = change["key"]
    rest = [r for r in rows if r is not change]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger, board = resources["ledger"], resources["board"]

        async def state() -> tuple[str, str]:
            link = (await links_by_key(env, ledger))[key]
            return link["state"], link["lane"]

        await gate_sweep(env, ledger, rows)
        opened = await state()
        assert opened[1] != "done"
        with pytest.raises(AssertionError, match="a sweep closed"):
            await act(env, ledger, "reopen", key)
        await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        assert await state() == ("gone", "done")
        assert (await page_rows(env, board, "overview"))[key]["can_reopen"] is True
        before = await links_by_key(env, ledger)

        # Reopen and its undo, each with a log row.
        undo = await act(env, ledger, "reopen", key)
        assert await state() == opened
        await act(env, ledger, "unreopen", key, **undo)
        assert await links_by_key(env, ledger) == before
        log = f"SELECT text FROM w.log WHERE key = '{key}' AND kind = 'person' ORDER BY \"at\""
        assert [r["text"] for r in await read_all(env, ledger, log)] == [
            "Reopened",
            "Reopening undone",
        ]

        # Reopened again: two complete reads without it leave it open.
        undo = await act(env, ledger, "reopen", key)
        for _ in range(2):
            sweep_id = await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
            assert await state() == opened
        result = await curate(env, ledger, sweep_id)
        assert result["rejected"] == 0, result
        await assert_every_page_evaluates(env, board)
        # Back in its source, the undo no longer applies and normal rules do.
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        with pytest.raises(AssertionError):
            await act(env, ledger, "unreopen", key, **undo)
        await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        assert await state() == ("gone", "done")
        # The person closes a reopened item, and no sweep brings it back.
        await act(env, ledger, "reopen", key)
        await act(env, ledger, "done", key)
        await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        focus = f"SELECT bucket FROM w.board_focus WHERE id = '{key}'"
        assert await read_all(env, ledger, focus) in ([], [{"bucket": "hidden"}])
        # Nor does its source, still reporting what the person finished.
        await gate_sweep(env, ledger, rows, reads=full_reads(*SOURCES))
        assert await read_all(env, ledger, focus) in ([], [{"bucket": "hidden"}])


async def test_a_reopened_item_of_two_sources_keeps_the_part_only_one_of_them_has(
    tmp_path: Path,
) -> None:
    """One source has its part again: the other part stays open, and the undo is over."""
    rows = GATE["rows"]
    change = next(r for r in rows if r["status"] == "waiting_review")
    question = {
        **next(r for r in rows if r["source"] == "chat"),
        "key": "chat:room/thread-9",
        "url": change["url"],
    }
    rest = [r for r in rows if r is not change]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, rows)
        await gate_sweep(env, ledger, [*rows, question])
        parts = f"SELECT key FROM w.links WHERE item_id = '{change['key']}' ORDER BY key"
        assert len(await read_all(env, ledger, parts)) == 2
        await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        undo = await act(env, ledger, "reopen", change["key"])
        for _ in range(2):
            await gate_sweep(env, ledger, [*rest, question], reads=full_reads(*SOURCES))
            links = await links_by_key(env, ledger)
            assert links[change["key"]]["state"] == change["status"]
            assert links[change["key"]]["lane"] != "done"
        missing = (
            f"SELECT missing_since IS NOT NULL AS m FROM w.board_items WHERE id = '{change['key']}'"
        )
        assert await read_all(env, ledger, missing) == [{"m": True}]
        with pytest.raises(AssertionError, match="changed"):
            await act(env, ledger, "unreopen", change["key"], **undo)


async def test_retired_updates_leave_the_updates_and_what_was_resolved(tmp_path: Path) -> None:
    """Fourteen new updates leave their source: no count, list or resolved row has them."""
    releases = [
        {
            "source": "tracker", "key": f"tracker:app/releases#{n}", "kind": "release",
            "status": "published", "title": f"Library {n} released",
            "url": f"https://example.org/app/releases/{n}", "owner": None, "waiting_on": None,
            "activity_days": 0,
        }
        for n in range(14)
    ]  # fmt: skip
    rows = GATE["rows"]
    keys = {r["key"] for r in releases}
    gone = next(r for r in rows if r["kind"] == "pr")
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger, board = resources["ledger"], resources["board"]
        count = "SELECT count(*) AS n FROM w.updates"
        await gate_sweep(env, ledger, rows + releases)
        (before,) = await read_all(env, ledger, count)
        assert before["n"] >= 14
        rest = [r for r in rows if r is not gone]
        await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        assert await read_all(env, ledger, count) == [{"n": before["n"] - 14}]
        assert not keys & set(await page_rows(env, board, "updates"))
        today = await page_rows(env, board, "overview")
        assert not keys & set(today)
        assert gone["key"] in today  # what is not an update still shows as resolved


@pytest.mark.parametrize("bundled_release", ["0_2_22"], indirect=True)
async def test_the_update_reopens_hand_entered_items_a_sweep_closed_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
) -> None:
    rows = GATE["rows"]
    lost, done, dropped = (next(r for r in rows if r["key"] == f"manual:m{n}") for n in (1, 3, 4))
    change = next(r for r in rows if r["kind"] == "pr")
    missing = [lost, done, dropped, change]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=release_config(bundled_release))
        ledger = resources["ledger"]
        merge = refreshing(
            json.loads((bundled_release / "merge.json").read_text()), bundled_release
        )
        for seen, reads in ((rows, []), ([r for r in rows if r not in missing], SOURCES)):
            sweep_id = await staged_sweep(env, ledger, seen, reads=full_reads(*reads))
            await sql(env, agent(), ledger, merge, sweep=sweep_id)
            if seen is rows:
                for name, row in (("done", done), ("drop", dropped)):
                    taken = action_sql(name, bundled_release)
                    await sql(env, owner_actor(OWNER), ledger, taken, key=row["key"])
        links = await links_by_key(env, ledger)
        assert {links[r["key"]]["state"] for r in missing} == {"gone"}

        await update(env, configuration_id, monkeypatch)
        links = await links_by_key(env, ledger)
        assert (links[lost["key"]]["state"], links[lost["key"]]["lane"]) == (
            "waiting_reply",
            "waiting",
        )
        for row in (done, dropped, change):
            assert links[row["key"]]["state"] == "gone", row["key"]
        rest = [r for r in rows if r not in missing]
        for _ in range(2):
            await gate_sweep(env, ledger, rest, reads=full_reads(*SOURCES))
        assert (await links_by_key(env, ledger))[lost["key"]]["lane"] == "waiting"
        # An item closed before the update kept no state; Reopen returns it to its lane.
        await act(env, ledger, "reopen", change["key"])
        assert (await links_by_key(env, ledger))[change["key"]]["lane"] != "done"

        # The person closes it; the maintenance running again changes nothing.
        await act(env, ledger, "done", lost["key"])
        person = f"SELECT * EXCLUDE (attrs) FROM w.items WHERE id = '{lost['key']}'"
        before = await read_all(env, ledger, person)
        await sql(env, agent(), ledger, json.loads((ROOT / "reopen.json").read_text()))
        assert await read_all(env, ledger, person) == before
        await assert_every_page_evaluates(env, resources["board"])


TARGETS = [
    {"id": "records", "type": "records", "label": "Records", "agent": ATLAS},
    {"id": "wiki", "type": "notes", "label": "Notes", "agent": ATLAS},
    {"id": "talk", "type": "chat", "label": "Chat", "agent": ATLAS},
]


def actions_config() -> dict[str, Any]:
    """The gate's setup with a target of each type and a source that offers a verb."""
    cfg = gate_config()
    cfg["targets"] = TARGETS
    next(s for s in cfg["sources"] if s["id"] == "ops")["actions"] = [{"verb": "acknowledge"}]
    return cfg


def approved_actions(rows: list[dict[str, Any]]) -> dict[str, tuple[str, dict[str, Any]]]:
    """One action of every kind a setup can allow: its target and params, by kind."""
    pr, other = [r["key"] for r in rows if r["kind"] == "pr"][:2]
    alert = next(r["key"] for r in rows if r["kind"] == "alert" and r["source"] == "ops")
    link = {"system": "chat", "key": "chat:room/1", "url": "https://example.org/chat/1"}
    thread = {"system": "mail", "key": "mail:77", "url": "https://example.org/mail/77"}
    return {
        "item.create": ("board", {"title": "Answer the question", "kind": "ask", "link": link}),
        "item.update": ("board", {"item_id": pr, "next_action": "Ask for a review"}),
        "item.link": ("board", {"item_id": pr, "link": {**thread, "role": "thread"}}),
        "item.plan": ("board", {"item_id": pr, "plan_day": "2026-01-05"}),
        "promise.add": (
            "board",
            {"item_id": pr, "direction": "mine", "who": "someone", "text": "Send the notes"},
        ),
        "watch.add": ("board", {"link_key": other, "status_in": ["merged"]}),
        "record.create": ("records", {"title": "Export fails"}),
        "record.update": ("records", {"record_key": "REC-1", "status": "open"}),
        "source.action": ("source:ops", {"verb": "acknowledge", "keys": [alert]}),
        "note.write": ("wiki", {"title": "Notes", "text": "What was said"}),
        "message.draft": ("talk", {"text": "Any news?"}),
        "message.send": ("talk", {"text": "Any news?"}),
    }


async def add_work(
    env: Any, ledger: str, actions: dict[str, tuple[str, dict[str, Any]]], links: str = ""
) -> None:
    """The person adds work, the agent proposes the actions, the person applies them all."""
    person = owner_actor(OWNER)
    await sql(env, person, ledger, action_sql("intake"), text="Look at it", links=links)
    (row,) = await read_all(
        env, ledger, "SELECT id FROM w.proposals WHERE state = 'open' AND interpreted_at IS NULL"
    )
    await sql(
        env,
        agent(),
        ledger,
        [
            'INSERT INTO w.proposal_actions (proposal_id, n, "group", kind, target, title, params, '
            "mode, selected) SELECT $id, CAST(r->>'n' AS INTEGER), 'Work', r->>'kind', "
            "r->>'target', r->>'kind', r->'params', p.mode, true "
            "FROM (SELECT unnest(from_json($rows, '[\"json\"]')) AS r) "
            "JOIN w.action_policy p ON p.kind = (r->>'kind') AND p.target = (r->>'target')",
            "UPDATE w.proposals SET interpreted_at = now(), summary = 'Work' WHERE id = $id",
        ],
        id=row["id"],
        rows=json.dumps(
            [
                {"n": n, "kind": kind, "target": target, "params": params}
                for n, (kind, (target, params)) in enumerate(actions.items(), 1)
            ]
        ),
    )
    await sql(env, person, ledger, action_sql("apply_proposal"), proposal_id=row["id"], selected="")


async def apply_schedule(tmp_path: Path, env: Any, resources: dict[str, str]) -> Any:
    """Runs the stored apply workflow as its schedule does: inside the engine's precheck."""
    engine, task, _ = await _engine(tmp_path, env)
    fire = task.model_copy(
        update={
            "task_id": "task_apply",
            "workflow_id": resources["apply"],
            "source_ref": resources["schedule.apply"],
            "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
            "result_data": {"vars": {"ledger": resources["ledger"]}},
            "workflow_state": None,
        }
    )

    async def run() -> Any:
        workflow = await WorkflowRegistry(env.factory).get(
            resources["apply"], owner_email=OWNER, project_id=PROJECT
        )
        assert workflow is not None
        fire_id = f"sfire_{uuid4().hex}"
        return await engine.run_schedule_precheck(
            task=fire,
            workflow=workflow,
            trigger_context={
                "type": "schedule",
                "fire_id": fire_id,
                "schedule_id": resources["schedule.apply"],
                "scheduled_fire_at": "2026-12-03T12:00:00Z",
                "timezone": "UTC",
            },
            fire_id=fire_id,
            attempt=1,
            before_write=AsyncMock(),
        )

    return run


RESULTS = "SELECT kind, result, reason FROM w.proposal_actions ORDER BY n"


@pytest.mark.parametrize("bundled_release", ["0_2_22"], indirect=True)
async def test_every_approved_action_runs_once_also_when_approved_before_the_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundled_release: Path,  # noqa: F811 - the imported fixture
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        # This release could not set up a source's actions; the update adds them.
        configuration_id, resources = await set_up(env, cfg={**gate_config(), "targets": TARGETS})
        ledger = resources["ledger"]
        await full_sweep(env, ledger, bundled_release, times=False)
        actions = approved_actions(GATE["rows"])
        in_source = {"source.action": actions.pop("source.action")}
        await add_work(env, ledger, actions)

        # The earlier release cannot apply on a board with items, and its schedule gave up.
        run = await apply_schedule(tmp_path, env, resources)
        with pytest.raises(PrecheckError):
            await run()
        assert {r["result"] for r in await read_all(env, ledger, RESULTS)} == {"pending"}
        async with env.factory() as db:
            schedule = await db.get(Schedule, resources["schedule.apply"])
            schedule.enabled = False
            schedule.disabled_reason = "auto_precheck_failures:5"
            schedule.consecutive_check_errors = 5
            schedule.next_fire_at = None
            await db.commit()

        await update(env, configuration_id, monkeypatch, actions_config())
        async with env.factory() as db:
            schedule = await db.get(Schedule, resources["schedule.apply"])
        assert schedule.enabled
        assert schedule.next_fire_at is not None
        await add_work(env, ledger, in_source)
        allowed = await read_all(
            env, ledger, "SELECT DISTINCT kind FROM w.action_policy WHERE mode <> 'never'"
        )
        assert {r["kind"] for r in allowed} == {*actions, *in_source}

        assert await run() == PrecheckIdle("Applied 6 actions, 0 failed.")
        assert await run() == PrecheckIdle("No action waits.")
        board = {k for k, (target, _) in actions.items() if target == "board"}
        actions |= in_source
        results = await read_all(env, ledger, RESULTS)
        assert sorted(results, key=lambda r: r["kind"]) == [
            {"kind": k, "result": "done" if k in board else "pending", "reason": None}
            for k in sorted(actions)
        ]
        pr = actions["item.update"][1]["item_id"]
        facts = (
            "SELECT i.next_action, CAST(i.plan_day AS VARCHAR) AS plan_day, "
            "(SELECT count(*) FROM w.links k WHERE k.item_id = i.id AND k.key = 'mail:77') AS links, "
            "(SELECT count(*) FROM w.promises p WHERE p.item_id = i.id) AS promises, "
            "(SELECT count(*) FROM w.items n WHERE n.id = 'chat:room/1') AS created, "
            "(SELECT count(*) FROM w.waits) AS watches FROM w.items i WHERE i.id = $id"
        )
        assert (await sql(env, agent(), ledger, facts, id=pr))["rows"] == [
            {
                "next_action": "Ask for a review",
                "plan_day": "2026-01-05",
                "links": 1,
                "promises": 1,
                "created": 1,
                "watches": 1,
            }
        ]
        watched = "SELECT item_id FROM w.proposal_actions WHERE kind = 'watch.add'"
        assert await read_all(env, ledger, watched) == [
            {"item_id": actions["watch.add"][1]["link_key"]}
        ]

        # The other targets: their agent claims one action at a time and records it.
        settings = {
            r["key"]: r["value"]
            for r in await read_all(
                env, ledger, "SELECT key, value FROM w.meta WHERE key IN ('authorize', 'targets')"
            )
        }
        claim = json.loads((ROOT / "claim.json").read_text())
        steps = json.loads((ROOT / "act.json").read_text())["steps"]
        record = next(s for s in steps if s["name"] == "record")["tool_call"]["args"]["sql"]
        done = (
            "UPDATE w.proposal_actions SET result = 'done', done_at = now() "
            "WHERE proposal_id = $proposal AND n = $n"
        )
        claimed = []
        for kind, (target, _) in actions.items():
            if kind in board:
                continue
            (row,) = (await sql(env, agent(), ledger, claim, target=target, **settings))["rows"]
            assert json.loads(row["target"])["id"] == target
            assert row["draft"] == (row["kind"] == "message.send")
            key = {"proposal": row["proposal_id"], "n": row["n"]}
            await sql(env, agent(), ledger, done, **key)
            recorded = await sql(env, agent(), ledger, record, **key)
            assert recorded["rows"] == [{"result": "done", "reason": ""}]
            claimed.append(row["kind"])
        assert claimed == [k for k in actions if k not in board]


async def test_work_a_person_added_with_a_link_stays_open_when_its_source_drops_it(
    tmp_path: Path,
) -> None:
    """Its key is the source's own, not `manual:`; a finished status still closes it."""
    rows = GATE["rows"]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=actions_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, rows)
        actions = approved_actions(rows)
        run = await apply_schedule(tmp_path, env, resources)
        await add_work(env, ledger, {k: actions[k] for k in ("item.create", "item.link")})
        await add_work(
            env, ledger, {"item.create": ("board", {"title": "Call back", "kind": "ask"})}
        )
        assert await run() == PrecheckIdle("Applied 3 actions, 0 failed.")
        (call,) = await read_all(env, ledger, "SELECT id FROM w.items WHERE title = 'Call back'")
        call_link = {"system": "mail", "key": "mail:79", "kind": "ask"}
        await add_work(
            env, ledger, {"item.link": ("board", {"item_id": call["id"], "link": call_link})}
        )
        assert await run() == PrecheckIdle("Applied 1 actions, 0 failed.")
        found = [
            {
                "source": source,
                "key": key,
                "kind": "ask",
                "status": "unanswered",
                "title": "Answer the question",
                "url": f"https://example.org/{key}",
                "owner": "person",
                "waiting_on": None,
                "activity_days": 1,
            }
            for source, key in (
                ("chat", "chat:room/1"),
                ("mail", "mail:77"),
                ("mail", "mail:78"),
                ("mail", "mail:79"),
            )
        ]
        everything = full_reads(*SOURCES)
        await gate_sweep(env, ledger, [*rows, *found], reads=everything)
        for _ in range(2):
            await gate_sweep(env, ledger, rows, reads=everything)
            links = await links_by_key(env, ledger)
            for key in ("chat:room/1", "mail:79"):
                assert (links[key]["state"], links[key]["lane"]) == ("unanswered", "needs_you")
            # A link of collected work and what only the sweep brought still close.
            assert links["mail:77"]["state"] == links["mail:78"]["state"] == "gone"
        answered = {**found[0], "status": "answered"}
        await gate_sweep(env, ledger, [*rows, answered], reads=everything)
        link = (await links_by_key(env, ledger))["chat:room/1"]
        assert (link["state"], link["lane"]) == ("answered", "done")


async def test_added_work_is_the_persons_and_outlives_its_source_in_the_recap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Added work has the person as owner, the recap names it unless a chat (or something
    nobody knows) is behind it, and a removed source's items stay, marked and told."""
    cfg = gate_config()
    for source in cfg["sources"]:
        source["conversations"] = source["id"] == "chat"
    rows = GATE["rows"]
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, rows)
        run = await apply_schedule(tmp_path, env, resources)
        known = next(r["url"] for r in rows if r["source"] == "tracker")
        talk = {"system": "chat", "key": "chat:room/9", "url": "https://example.org/chat/9"}
        other = {"system": "mail", "key": "mail:elsewhere"}
        for title, link, links in (
            ("Call back", None, ""),
            ("Read the letter", None, known),
            ("Read a page", None, "https://example.org/unknown"),
            ("Answer the room", talk, talk["url"]),
            # Another account of a system the board reads: only a sweep would vouch for it.
            ("Answer the note", other, ""),
        ):
            params = {"title": title, "kind": "ask", **({"link": link} if link else {})}
            await add_work(env, ledger, {"item.create": ("board", params)}, links)
        for _ in range(5):
            await run()
        added = "SELECT id, title, owner FROM w.items WHERE id LIKE 'item:%' OR id IN ('chat:room/9', 'mail:elsewhere')"
        items = {r["title"]: r for r in await read_all(env, ledger, added)}
        assert {t: r["owner"] for t, r in items.items()} == dict.fromkeys(
            ("Call back", "Read the letter", "Read a page", "Answer the room", "Answer the note"),
            "person",
        )
        assert items["Call back"]["id"] in await page_rows(env, resources["board"], "board")

        # The source reads the linked one and names no owner: it stays the person's.
        room = {
            "source": "chat", "key": "chat:room/9", "kind": "ask", "status": "unanswered", "title": "Answer the room",
            "url": talk["url"], "owner": None, "waiting_on": None, "activity_days": 1,
        }  # fmt: skip
        await gate_sweep(env, ledger, [*rows, room])
        assert {r["owner"] for r in await read_all(env, ledger, added)} == {"person"}

        async def told() -> dict[str, str]:
            found = await read_all(
                env, ledger, "SELECT title, source, known_by FROM w.recap_items ORDER BY title"
            )
            assert "chat" not in {r["source"] for r in found}
            by_hand = {r["title"] for r in found if r["known_by"] == "hand"}
            assert by_hand == {"Call back", "Read the letter"}
            return {r["title"]: r["known_by"] for r in found if r["source"] == "mail"}

        mail = await told()
        assert mail and set(mail.values()) == {"source"}

        cfg["sources"] = [s for s in cfg["sources"] if s["id"] not in ("mail", "chat")]
        await update(env, configuration_id, monkeypatch, cfg)
        assert await told() == dict.fromkeys(mail, "past")
        links = "SELECT i.id, k.source FROM w.items i JOIN w.links k ON k.key = i.id WHERE i.lane <> 'done'"
        source = {r["id"]: r["source"] for r in await read_all(env, ledger, links)}
        shown = [
            r for r in await assert_every_page_evaluates(env, resources["board"]) if "f_fresh" in r
        ]
        gone = [r for r in shown if source.get(r["key"]) in ("mail", "chat")]
        assert gone
        assert {r["f_fresh"] for r in gone} == {'["unread"]'}
        assert any("No longer read" in (r.get("note") or "") for r in gone)
        assert not [r for r in shown if r not in gone and "unread" in r["f_fresh"]]


async def test_the_update_gives_added_work_its_owner_once(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=gate_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, GATE["rows"])
        run = await apply_schedule(tmp_path, env, resources)
        for title in ("First", "Second"):
            await add_work(env, ledger, {"item.create": ("board", {"title": title, "kind": "ask"})})
            await run()
        step = json.loads((ROOT / "reopen.json").read_text())
        owners = (
            "SELECT title, owner FROM w.items WHERE title IN ('First', 'Second') ORDER BY title"
        )
        others = "SELECT id, owner FROM w.items WHERE NOT starts_with(id, 'item:') AND NOT starts_with(id, 'manual:') ORDER BY id"
        before = await read_all(env, ledger, others)
        await sql(
            env,
            agent(),
            ledger,
            [
                "DELETE FROM w.meta WHERE key = 'owned_manual'",
                "UPDATE w.items SET owner = CASE title WHEN 'Second' THEN 'dana' END WHERE title IN ('First', 'Second')",
            ],
        )
        await sql(env, agent(), ledger, step)
        assert [r["owner"] for r in await read_all(env, ledger, owners)] == ["person", "dana"]
        assert await read_all(env, ledger, others) == before
        await sql(env, agent(), ledger, ["UPDATE w.items SET owner = NULL WHERE title = 'First'"])
        await sql(env, agent(), ledger, step)
        assert [r["owner"] for r in await read_all(env, ledger, owners)] == [None, "dana"]


async def test_one_repeated_or_incomplete_action_does_not_stop_the_others(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=actions_config())
        ledger = resources["ledger"]
        await gate_sweep(env, ledger, GATE["rows"])
        create = {"item.create": approved_actions(GATE["rows"])["item.create"]}
        await add_work(env, ledger, create)
        await add_work(env, ledger, create)
        link = {"system": "mail", "key": "mail:80"}
        pr = next(r["key"] for r in GATE["rows"] if r["kind"] == "pr")
        long_link = {"system": "mail", "key": "mail:" + "8" * 300, "role": "other"}
        await add_work(env, ledger, {"item.link": ("board", {"item_id": pr, "link": long_link})})
        await add_work(
            env,
            ledger,
            {
                "item.link": ("board", {"link": link}),
                "watch.add": ("board", {"status_in": ["merged"]}),
                "promise.add": ("board", {"direction": "mine", "who": "someone", "text": "Send"}),
            },
        )
        run = await apply_schedule(tmp_path, env, resources)
        assert await run() == PrecheckIdle("Applied 3 actions, 3 failed.")
        results = await read_all(
            env,
            ledger,
            "SELECT kind, result, reason FROM w.proposal_actions ORDER BY kind, result, reason",
        )
        assert [tuple(r.values()) for r in results] == [
            ("item.create", "done", None),
            ("item.create", "failed", "already on the board"),
            ("item.link", "done", None),
            ("item.link", "failed", "unknown item"),
            ("promise.add", "done", None),
            ("watch.add", "failed", "unknown link"),
        ]


async def test_an_approved_action_the_board_cannot_carry_out_says_so(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=actions_config())
        ledger = resources["ledger"]
        create = {"item.create": approved_actions(GATE["rows"])["item.create"]}
        await add_work(env, ledger, create)

        async def shown() -> tuple[str, str]:
            # Each filter evaluates the page again, with the same row.
            (row,) = {
                (r["mode"], r["reason"])
                for r in await assert_every_page_evaluates(env, resources["board"])
                if r.get("title") == "item.create" and "mode" in r
            }
            return row

        assert await shown() == ("running", "")
        await backdate_approval(env, ledger)
        assert await shown() == (
            "not done yet",
            "The board could not do this yet. The app details say why.",
        )


async def backdate_approval(env: Any, ledger: str) -> None:
    """The approval and its log row an hour earlier, as the ledger holds them then."""
    await sql(
        env,
        owner_actor(OWNER),
        ledger,
        "UPDATE w.proposal_actions SET authorized_at = authorized_at - INTERVAL 1 HOUR",
    )
