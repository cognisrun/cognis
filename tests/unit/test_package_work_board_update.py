"""A Work board set up on a 0.1 release updates to the bundled board and converts its ledger.

The 0.1 ledger (version 1) is seeded by that release's own sweep SQL and board
actions, then the update runs the bundled migration (docs/specs/work-board-v2.md §1):
every item keeps its key, lane, person state, snooze and log, and gets one link.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from hashlib import md5
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import DeliverableRow
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import (
    BOARD,
    MERGE,
    OPEN,
    STAGE,
    agent,
    board_blocks,
    config,
    resources_of,
    set_up,
    sql,
    sweep,
)
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).resolve().parents[2] / "cognis/system_skills/work-board"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RELEASES = ["0_1_0", "0_1_1", "0_1_2", "0_1_3"]

# Every kind and a status of each lane: (kind, status, lane).
STATES = [
    ("pr", "draft", "watch"),
    ("pr", "waiting_review", "waiting"),
    ("pr", "changes_requested", "needs_you"),
    ("pr", "approved_green", "needs_you"),
    ("pr", "approved_failing", "needs_you"),
    ("pr", "dirty_conflict", "needs_you"),
    ("review_request", "requested", "needs_you"),
    ("issue", "open", "watch"),
    ("issue", "assigned_me", "needs_you"),
    ("issue", "stale", "needs_you"),
    ("issue", "in_progress", "waiting"),
    ("ask", "unanswered", "needs_you"),
    ("ask", "waiting_reply", "waiting"),
    ("alert", "firing_critical", "needs_you"),
    ("alert", "firing_warning", "watch"),
    ("meeting", "prep_needed", "needs_you"),
    ("meeting", "scheduled", "watch"),
    ("deploy", "failed", "needs_you"),
    ("deploy", "succeeded", "watch"),
]
SOURCES = ("tracker", "mail", "ops")
SOURCE_OF = {"ask": "mail", "alert": "ops", "meeting": "ops", "deploy": "ops"}


def board_config() -> dict[str, Any]:
    """The test sources plus one for alerts, meetings and deploys, so every kind is seeded.

    A 0.1 setup names no presets: its config schema had none.
    """
    cfg = config()
    del cfg["presets"]
    cfg["sources"][1].update(label="Mail", system="mail")
    cfg["sources"].append(
        {
            "id": "ops",
            "label": "Operations",
            "system": "ops",
            "agent": cfg["agent"],
            "collect": {"kind": "program", "ref": "mcp:mcp_example:list_alerts"},
            "kinds": ["alert", "meeting", "deploy"],
            "delta_minutes": 30,
        }
    )
    return cfg


ITEMS_V1 = (
    "SELECT key, system, kind, url, title, summary_md, lane, status, owner, waiting_on, due_at, "
    "priority, first_seen_at, last_seen_at, last_verified_at, fingerprint, sweep_id, source, "
    "person_state, person_fingerprint, snoozed_until, journal_item_id, swept_at, person_at "
    "FROM w.items ORDER BY key"
)
KEPT = ["log", "runs", "evidence", "sweeps"]


@pytest.fixture
def bundled_release(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """The bundled Work board as an earlier release."""
    fixture = FIXTURES / f"work_board_{request.param}"
    root = tmp_path / "system_skills"
    shutil.copytree(fixture, root / "work-board")
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()
    yield fixture
    monkeypatch.undo()
    bundled_packages.cache_clear()


async def board_payload(env, lineage_id: str) -> dict:
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, lineage_id)
    await hydrate_deliverable_payload(head, env.store)
    return head.rich_payload


def action(actions: dict[str, Any], name: str) -> list[str]:
    """An old board action's SQL with its document placeholders filled as the board does."""
    sql_ = actions[name]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
    return [
        re.sub(r"\$\{q:[a-z_]+\}", "text", s).replace("${timezone}", "UTC")
        for s in (sql_ if isinstance(sql_, list) else [sql_])
    ]


async def seed(env, ledger: str, release: Path) -> list[tuple[str, str, str, str]]:
    """Two sweeps and the person's actions under the old release: 57 open items."""
    old_sweep = json.loads((release / "sweep.json").read_text())
    old_open = next(s for s in old_sweep["steps"] if s["name"] == "open")["tool_call"]["args"]
    old_merge = json.loads((release / "merge.json").read_text())
    actions = json.loads((release / "board.rich.json").read_text())["actions"]
    # Only what that release's vocabulary knows.
    vocabulary = (release / "schema.sql").read_text()
    rows = [
        (
            f"{SOURCE_OF.get(kind, 'tracker')}:{kind}-{status}#{n}",
            kind,
            status,
            f"{kind} {status} {n}",
        )
        for n in range(3)
        for kind, status, _ in STATES
        if f"('{kind}', '{status}'" in vocabulary
    ]
    for verified, extra in (("2026-01-05 09:00:00+00", []), ("2026-01-06 09:00:00+00", ["merged"])):
        sweep_id = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            old_open["sql"],
            sweep=sweep_id,
            mode="full",
            sources=json.dumps(list(SOURCES)),
            key=None,
            request=None,
        )
        staged = list(rows)
        if extra:
            # The second sweep sees one item merged: it retires with its log.
            staged[0] = (rows[0][0], "pr", "merged", rows[0][3])
        for key, kind, status, title in staged:
            await sql(
                env,
                agent(),
                ledger,
                STAGE,
                sweep=sweep_id,
                source=key.split(":")[0],
                key=key,
                kind=kind,
                status=status,
                title=title,
                verified=verified,
            )
        for source in SOURCES:
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
                sweep=sweep_id,
                source=source,
            )
        await sql(env, agent(), ledger, old_merge, sweep=sweep_id)
    person = owner_actor(OWNER)
    await sql(env, person, ledger, action(actions, "done"), key=rows[1][0])
    await sql(env, person, ledger, action(actions, "drop"), key=rows[2][0])
    await sql(
        env,
        person,
        ledger,
        action(actions, "snooze"),
        key=rows[3][0],
        until="2099-01-01 08:00:00+00",
    )
    await sql(
        env, person, ledger, action(actions, "link_journal"), key=rows[4][0], journal_item="j_1"
    )
    await sql(env, person, ledger, action(actions, "note"), key=rows[5][0], text="Asked twice")
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.runs (work_id, key, verb, agent, started_at, final_state, result_md, "
        "result_ref, finished_at) VALUES ('task:t1', $key, 'work_on', NULL, now(), 'done', "
        "'Earlier run', NULL, now())",
        key=rows[6][0],
    )
    return rows


async def read_all(env, ledger: str, query: str) -> list[dict[str, Any]]:
    """Every row of an ordered query, paged below the data_sql preview limit."""
    rows: list[dict[str, Any]] = []
    while True:
        page = await sql(env, owner_actor(OWNER), ledger, f"{query} LIMIT 10 OFFSET {len(rows)}")
        assert not page["truncated"]
        rows += page["rows"]
        if len(page["rows"]) < 10:
            return rows


async def snapshot(env, ledger: str, items_sql: str) -> dict[str, Any]:
    shot = {"items": await read_all(env, ledger, items_sql)}
    for table in KEPT:
        shot[table] = await read_all(env, ledger, f"SELECT * FROM w.{table} ORDER BY ALL")
    return shot


async def update_to_bundled(
    env,
    configuration_id: str,
    monkeypatch: pytest.MonkeyPatch,
    from_version: str = "1",
    cfg: dict[str, Any] | None = None,
) -> Any:
    monkeypatch.undo()
    bundled_packages.cache_clear()
    async with env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    service = await make_service(env)
    request: dict[str, Any] = {
        "package_id": BOARD,
        "configuration_id": configuration_id,
        "action": "configure",
    }
    if cfg is not None:
        request["config"] = cfg
    update = await service.create_plan(OWNER, PackagePlanRequest.model_validate(request))
    assert (
        update.package_version == json.loads((ROOT / "cognis-package.json").read_text())["version"]
    )
    (ledger_op,) = [op for op in update.operations if op.resource_key == "ledger"]
    assert ledger_op.action == "update"
    assert (ledger_op.diff[0].from_, ledger_op.diff[0].to) == (from_version, "4")
    applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
    assert applied.status == "applied", applied
    return update


@pytest.mark.parametrize("bundled_release", RELEASES, indirect=True)
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_0_1_board_converts_its_ledger_and_keeps_every_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundled_release: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env, cfg=board_config())
        ledger, board = resources["ledger"], resources["board"]
        rows = await seed(env, ledger, bundled_release)
        before = await snapshot(env, ledger, ITEMS_V1)
        seeded = {key for key, *_ in rows}
        assert {row["key"] for row in before["items"]} == seeded, sorted(
            seeded - {row["key"] for row in before["items"]}
        )
        assert len(rows) >= 50, len(rows)
        assert {row["kind"] for row in before["items"]} == {kind for kind, _, _ in STATES}
        assert {row["lane"] for row in before["items"]} == {"needs_you", "waiting", "watch", "done"}

        update = await update_to_bundled(env, configuration_id, monkeypatch)
        assert (await resources_of(env, configuration_id))["ledger"] == ledger

        # Every 0.1 item is a v4 item with the same id, lane, person state and snooze,
        # and one origin link that carries its source facts. Fingerprints move to formula
        # 3 (no title or summary); a done item stays hidden because its person
        # fingerprint moves with it.
        after = await snapshot(
            env,
            ledger,
            "SELECT i.id AS key, k.system, i.kind, k.url, i.title, i.summary_md, i.lane, "
            "k.state AS status, i.owner, i.waiting_on, i.due_at, i.priority, i.first_seen_at, "
            "i.last_seen_at, i.last_verified_at, i.fingerprint, i.sweep_id, k.source, "
            "i.person_state, i.person_fingerprint, i.snoozed_until, i.journal_item_id, "
            "i.swept_at, i.person_at FROM w.items i JOIN w.links k ON k.item_id = i.id "
            "ORDER BY i.id",
        )
        moved = ("fingerprint", "person_fingerprint")
        assert [{k: v for k, v in row.items() if k not in moved} for row in after["items"]] == [
            {k: v for k, v in row.items() if k not in moved} for row in before["items"]
        ]
        assert [
            (row["person_fingerprint"] is None, row["person_fingerprint"] == row["fingerprint"])
            for row in after["items"]
        ] == [
            (row["person_fingerprint"] is None, row["person_fingerprint"] == row["fingerprint"])
            for row in before["items"]
        ]
        assert [row["fingerprint"] for row in after["items"]] == [
            md5(
                f"{row['kind']}|{row['status']}|{row['owner'] or ''}|{row['waiting_on'] or ''}|"
                f"{row['url'] or ''}".encode()
            ).hexdigest()
            for row in before["items"]
        ]
        assert after["evidence"] == before["evidence"]
        # Sweeps and runs keep every value; later releases only add columns.
        assert [{k: row[k] for k in before["sweeps"][0]} for row in after["sweeps"]] == before[
            "sweeps"
        ]
        # The log only grows.
        assert [row for row in after["log"] if row in before["log"]] == before["log"]
        assert [{k: row[k] for k in before["runs"][0]} for row in after["runs"]] == before["runs"]
        links = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT count(*) AS n, count(*) FILTER (WHERE role = 'origin' AND key = item_id) "
                "AS origin, (SELECT value FROM w.meta WHERE key = 'schema_version') AS version, "
                "(SELECT value FROM w.meta WHERE key = 'upgraded_presets') AS presets, "
                "(SELECT count(*) FROM information_schema.tables WHERE table_name IN "
                "('items_prev', 'status_lanes')) AS leftover FROM w.links",
            )
        )["rows"][0]
        assert links == {
            "n": len(rows),
            "origin": len(rows),
            "version": "4",
            "presets": '["engineering"]',
            "leftover": 0,
        }

        # The same sources read again change nothing, and the person's done stays hidden.
        again = await sweep(
            env,
            ledger,
            [
                (key.split(":")[0], key, kind, "merged" if n == 0 else status, title)
                for n, (key, kind, status, title) in enumerate(rows)
            ],
            list(SOURCES),
            SOURCES,
            verified="2026-01-06 09:00:00+00",
        )
        assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)
        stable = [
            "lane",
            "title",
            "fingerprint",
            "person_state",
            "person_fingerprint",
            "snoozed_until",
            "journal_item_id",
            "person_at",
        ]
        swept = await read_all(
            env, ledger, f"SELECT id AS key, {', '.join(stable)} FROM w.items ORDER BY id"
        )
        assert swept == [{k: item[k] for k in ["key", *stable]} for item in after["items"]]
        # The engineering preset the upgrade recorded classifies every item.
        classes = await read_all(
            env, ledger, "SELECT DISTINCT kind, family, area FROM w.items ORDER BY ALL"
        )
        families = {
            "pr": "task",
            "review_request": "request",
            "issue": "task",
            "ask": "request",
            "alert": "signal",
            "meeting": "meeting",
            "deploy": "signal",
        }
        assert {(row["kind"], row["family"]) for row in classes} == {
            (kind, families[kind]) for kind in {row["kind"] for row in classes}
        }
        assert all(row["area"] for row in classes), classes
        again = await sweep(
            env,
            ledger,
            [
                (key.split(":")[0], key, kind, "merged" if n == 0 else status, title)
                for n, (key, kind, status, title) in enumerate(rows)
            ],
            list(SOURCES),
            SOURCES,
            verified="2026-01-06 09:00:00+00",
        )
        assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)

        # Work recorded before the Agents page shows on it.
        runs = await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "SELECT work_id, title, result FROM w.agent_runs",
        )
        assert [(r["work_id"], r["title"], r["result"]) for r in runs["rows"]] == [
            ("task:t1", rows[6][3], "Earlier run")
        ]

        # The new board reads the converted ledger.
        new = await board_payload(env, board)
        assert {"intake", "apply_proposal", "record_work"} <= set(new["actions"])
        for block_id in ("top", "next_up", "rest"):
            listed = next(b for b in board_blocks(new) if b.get("id") == block_id)
            assert listed["item"]["work"]["agents"] == [update.config["agent"]]
        async with env.factory() as db:
            revisions = await db.scalar(
                sa.select(sa.func.count()).where(DeliverableRow.lineage_id == board)
            )
        assert revisions == 2


def real_shaped_config(mail_prefix: str) -> dict[str, Any]:
    """A 0.1.3 setup as people configured it: key prefixes and rules per source, a lane
    override with a definition, owners, a program source with a transform and fixed
    arguments, a kind of another system's source (`ask` under the tracker) and no
    authorize."""
    cfg = config()
    del cfg["presets"]
    agent_id = cfg["agent"]
    cfg.update(
        owners=["person", "person@example.com"],
        owner_statuses=["issue/in_progress"],
        workers=[agent_id],
        lanes=[
            {
                "kind": "pr",
                "status": "failing_unreviewed",
                "lane": "needs_you",
                "definition": "An open change whose checks fail and that has no review yet.",
            }
        ],
        sources=[
            {
                "id": "tracker",
                "label": "Tracker",
                "system": "tracker",
                "agent": agent_id,
                "collect": {"kind": "skill", "ref": "example-tracker-skill"},
                "kinds": ["pr", "review_request", "issue", "ask"],
                "key_prefix": "tracker:",
                "key_rule": "tracker:<project>#<number>",
                "delta_minutes": 15,
            },
            {
                "id": "mail",
                "label": "Mail",
                "system": "mail",
                "agent": agent_id,
                "collect": {"kind": "skill", "ref": "example-mail-skill"},
                "kinds": ["ask"],
                "key_prefix": mail_prefix,
                "key_rule": f"{mail_prefix}<message id>",
                "delta_minutes": 30,
            },
            {
                "id": "ops",
                "label": "Operations",
                "system": "ops",
                "agent": agent_id,
                "collect": {
                    "kind": "program",
                    "ref": "mcp:mcp_example:list_alerts",
                    "args": {"active": True},
                    "transform": "SELECT 'ops:' || json_extract_string(j, '$.name') AS key, "
                    "'alert' AS kind, json_extract_string(j, '$.name') AS title, "
                    "'firing_warning' AS status FROM (SELECT unnest(from_json(data, "
                    "'[\"json\"]')) AS j FROM result)",
                },
                "kinds": ["alert"],
                "key_prefix": "ops:",
                "key_rule": "ops:<alert name>",
                "delta_minutes": 5,
            },
            {
                "id": "notes",
                "label": "Notes",
                "system": "notes",
                "agent": agent_id,
                "collect": {"kind": "skill", "ref": "example-notes-skill"},
                "kinds": ["ask"],
                "key_prefix": "notes:",
                "key_rule": "notes:<path>#<heading>",
                "delta_minutes": 30,
            },
        ],
    )
    return cfg


# A stage row without a url, as alert and note collectors write them.
STAGE_NO_URL = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, "
    "last_verified_at, evidence_line) VALUES ($sweep, $source, $key, $source, $kind, $title, "
    "$status, now(), 'seen in a test')"
)


@pytest.mark.parametrize("bundled_release", ["0_1_3"], indirect=True)
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_real_shaped_0_1_3_board_updates_with_presets_and_areas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundled_release: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        # Mail items were entered by hand (manual:<id>) before the mail source had keys.
        configuration_id, resources = await set_up(env, cfg=real_shaped_config("manual:"))
        ledger = resources["ledger"]
        old_sweep = json.loads((bundled_release / "sweep.json").read_text())
        old_open = next(s for s in old_sweep["steps"] if s["name"] == "open")["tool_call"]
        old_merge = json.loads((bundled_release / "merge.json").read_text())
        rows = [
            ("tracker", "tracker:core#1", "pr", "failing_unreviewed", True),
            ("tracker", "tracker:core#2", "pr", "waiting_review", True),
            ("tracker", "tracker:core#3", "ask", "unanswered", True),
            *[("mail", f"manual:{uuid4()}", "ask", "unanswered", True) for _ in range(3)],
            *[("ops", f"ops:alert{n}", "alert", "firing_warning", False) for n in range(4)],
            ("ops", "ops:alert9", "alert", "firing_critical", False),
            ("notes", "notes:plan.md#call", "ask", "waiting_reply", False),
            ("notes", "notes:plan.md#send", "ask", "unanswered", False),
        ]
        sweep_id = "sw_" + uuid4().hex
        sources = ["tracker", "mail", "ops", "notes"]
        await sql(
            env,
            agent(),
            ledger,
            old_open["args"]["sql"],
            sweep=sweep_id,
            mode="full",
            sources=json.dumps(sources),
            key=None,
            request=None,
        )
        for source, key, kind, status, has_url in rows:
            await sql(
                env,
                agent(),
                ledger,
                STAGE.replace("'tracker'", "$source") if has_url else STAGE_NO_URL,
                sweep=sweep_id,
                source=source,
                key=key,
                kind=kind,
                status=status,
                title=f"{kind} {key[-6:]}",
                **({"verified": None} if has_url else {}),
            )
        for source in sources:
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
                sweep=sweep_id,
                source=source,
            )
        await sql(env, agent(), ledger, old_merge, sweep=sweep_id)
        # A seed sweep written by hand under 0.1.0: its sources are a JSON string.
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.sweeps (sweep_id, mode, sources, item_key, started_at, finished_at) "
            "VALUES ('sw_hand', 'seed', to_json('[\"mail\"]'), NULL, now(), now())",
        )
        before = await read_all(env, ledger, "SELECT key, lane, url FROM w.items ORDER BY key")
        assert len(before) == len(rows)
        assert sum(row["url"] is None for row in before) == 7
        # A quick sweep that has staged its rows and not merged yet (it failed, or the
        # update runs between its steps).
        unfinished = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            old_open["args"]["sql"],
            sweep=unfinished,
            mode="delta",
            sources=json.dumps(["mail", "ops"]),
            key=None,
            request=None,
        )
        for source, key, kind, status, has_url in rows:
            if source in ("mail", "ops"):
                await sql(
                    env,
                    agent(),
                    ledger,
                    STAGE.replace("'tracker'", "$source") if has_url else STAGE_NO_URL,
                    sweep=unfinished,
                    source=source,
                    key=key,
                    kind=kind,
                    status=status,
                    title=f"{kind} {key[-6:]}",
                    **({"verified": None} if has_url else {}),
                )

        cfg = real_shaped_config("mail:")
        cfg["presets"] = ["engineering"]
        cfg["areas"] = [
            {"id": "alerting", "label": "Alerting", "match": {"systems": ["ops"]}},
            {"id": "code", "label": "Code", "match": {"systems": ["tracker"]}},
            {"id": "comms", "label": "Mail and notes", "match": {"systems": ["mail", "notes"]}},
        ]
        await update_to_bundled(env, configuration_id, monkeypatch, cfg=cfg)

        after = await read_all(
            env,
            ledger,
            "SELECT i.id AS key, i.lane, k.url, i.area FROM w.items i "
            "JOIN w.links k ON k.item_id = i.id ORDER BY i.id",
        )
        assert [(r["key"], r["lane"], r["url"]) for r in after] == [
            (r["key"], r["lane"], r["url"]) for r in before
        ]
        sweeps = await read_all(
            env, ledger, "SELECT json_type(sources) AS t FROM w.sweeps WHERE sweep_id = 'sw_hand'"
        )
        assert sweeps == [{"t": "ARRAY"}]

        # The next sweep merges the hand-entered and the url-less rows as before.
        mail_key = next(key for source, key, *_ in rows if source == "mail")
        next_sweep = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=next_sweep,
            mode="full",
            sources=json.dumps(sources),
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        for source, key, kind, status, has_url in rows:
            await sql(
                env,
                agent(),
                ledger,
                STAGE.replace("'tracker'", "$source") if has_url else STAGE_NO_URL,
                sweep=next_sweep,
                source=source,
                key=key,
                kind=kind,
                status=status,
                title=f"{kind} {key[-6:]}",
                **({"verified": None} if has_url else {}),
            )
        for source in sources:
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
                sweep=next_sweep,
                source=source,
            )
        await sql(env, agent(), ledger, MERGE, sweep=next_sweep)
        lanes = await read_all(env, ledger, "SELECT id AS key, lane, area FROM w.items ORDER BY id")
        assert {r["key"]: r["lane"] for r in lanes} == {r["key"]: r["lane"] for r in before}
        areas = {r["key"]: r["area"] for r in lanes}
        # No configured area takes the signal family, so `signals` comes first (§14.1)
        # and takes the alerts before the setup's system-matched area.
        assert (areas[mail_key], areas["tracker:core#3"], areas["ops:alert9"]) == (
            "comms",
            "code",
            "signals",
        )

        # A `manual:` key stays with its source: another source cannot take it over.
        with pytest.raises(AssertionError, match="belongs to another source"):
            await sql(
                env,
                agent(),
                ledger,
                STAGE_NO_URL,
                sweep=next_sweep,
                source="notes",
                key=mail_key,
                kind="ask",
                status="unanswered",
                title="Taken over",
            )


ITEMS_V3 = (
    "SELECT i.id AS key, k.system, i.kind, k.url, i.title, i.summary_md, i.lane, "
    "k.state AS status, i.owner, i.waiting_on, i.due_at, i.priority, i.first_seen_at, "
    "i.last_seen_at, i.last_verified_at, i.sweep_id, k.source, i.person_state, "
    "i.snoozed_until, i.journal_item_id, i.swept_at, i.person_at, k.role "
    "FROM w.items i JOIN w.links k ON k.item_id = i.id ORDER BY i.id, k.key"
)


@pytest.mark.parametrize("bundled_release", ["0_2_0"], indirect=True)
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_0_2_0_board_moves_to_presets_and_keeps_its_authorizations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundled_release: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        cfg = board_config()
        target = {"id": "tracker_records", "label": "Tracker", "agent": cfg["agent"]}
        cfg_0_2_0 = {
            **cfg,
            "targets": [{**target, "type": "tickets"}],
            "authorize": [{"kind": "ticket.update", "mode": "ask"}],
        }
        configuration_id, resources = await set_up(env, cfg=cfg_0_2_0)
        ledger = resources["ledger"]
        rows = await seed(env, ledger, bundled_release)

        # The person approves a ticket update the board proposed under 0.2.0.
        actions = json.loads((bundled_release / "board.rich.json").read_text())["actions"]
        person = owner_actor(OWNER)
        await sql(env, person, ledger, action(actions, "intake"), text="Close it", links="")
        (proposal,) = (await sql(env, agent(), ledger, "SELECT id FROM w.proposals"))["rows"]
        pid = proposal["id"]
        await sql(
            env,
            agent(),
            ledger,
            [
                'INSERT INTO w.proposal_actions (proposal_id, n, "group", kind, target, title, '
                "params, item_id, mode, selected, result, reason) VALUES ($pid, 1, 'Close', "
                "'ticket.update', 'tracker_records', 'Close it', "
                'CAST(\'{"ticket_key": "T-1", "change": "close"}\' AS JSON), NULL, \'ask\', '
                "true, NULL, NULL)",
                "UPDATE w.proposals SET interpreted_at = now(), summary = 'Close' WHERE id = $pid",
            ],
            pid=pid,
        )
        await sql(
            env, person, ledger, action(actions, "apply_proposal"), proposal_id=pid, selected="1"
        )
        before = await snapshot(env, ledger, ITEMS_V3)
        assert len(before["items"]) >= 50

        # The setup agent moves the target to the records type in the same update.
        update = await update_to_bundled(
            env,
            configuration_id,
            monkeypatch,
            from_version="3",
            cfg={
                **cfg,
                "targets": [{**target, "type": "records"}],
                "authorize": [{"kind": "record.update", "mode": "ask"}],
            },
        )
        assert update.config["targets"][0]["type"] == "records"

        after = await snapshot(env, ledger, ITEMS_V3)
        renamed = {"pr": "record", "issue": "record", "alert": "signal", "deploy": "signal"}
        assert after["items"] == [
            {**row, "role": renamed.get(row["role"], row["role"])}
            if row["role"] != "origin"
            else row
            for row in before["items"]
        ]
        assert [row for row in after["log"] if row in before["log"]] == [
            row for row in before["log"] if row["kind"] != "authorized"
        ]
        converted = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT kind, CAST(params AS VARCHAR) AS params, authorized, "
                "(SELECT value FROM w.meta WHERE key = 'upgraded_presets') AS presets, "
                "(SELECT value FROM w.meta WHERE key = 'schema_version') AS version "
                "FROM w.proposal_actions WHERE proposal_id = $pid",
                pid=pid,
            )
        )["rows"]
        assert [{**r, "params": json.loads(r["params"])} for r in converted] == [
            {
                "kind": "record.update",
                "params": {"record_key": "T-1", "change": "close"},
                "authorized": "approved",
                "presets": '["engineering"]',
                "version": "4",
            }
        ]

        # The guard accepts the converted ledger: a sweep of the same sources commits and
        # changes nothing.
        again = await sweep(
            env,
            ledger,
            [
                (key.split(":")[0], key, kind, "merged" if n == 0 else status, title)
                for n, (key, kind, status, title) in enumerate(rows)
            ],
            list(SOURCES),
            SOURCES,
            verified="2026-01-06 09:00:00+00",
        )
        assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)
