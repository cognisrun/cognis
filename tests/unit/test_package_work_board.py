"""Work board (cognis.work-board): setup, ledger merge and guard, sweep planning, live updates."""

from __future__ import annotations

import json
import re
import shutil
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from jsonschema import Draft202012Validator

from cognis.api.package_models import PackagePlanRequest
from cognis.core.artifact_revisions import ContentActor
from cognis.core.data_sql import controller_sql
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService, seed_bundled_packages
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.core.workflow_rendering import WorkflowRenderer
from cognis.store.models import (
    Agent,
    ArtifactGrantRow,
    DeliverableRow,
    PackageLedgerRow,
    ProjectAgentRow,
    Schedule,
)
from cognis.store.queries import create_project
from tests.unit import journal_skill_support
from tests.unit.package_env import ATLAS, BROOK, OWNER, PackageEnv, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_project_apps import PROJECT, seed_project

pytestmark = pytest.mark.asyncio

BOARD = "cognis.work-board"
SECOND = "proj_second"


def config(agent: str = ATLAS, **changes: Any) -> dict[str, Any]:
    """Two sources of the engineering preset: a program collector and a skill for mail."""
    return {
        "agent": agent,
        "timezone": "Europe/Prague",
        "presets": ["engineering"],
        "working_hours": {"days": [1, 2, 3, 4, 5], "start": "08:00", "end": "18:00"},
        "sources": [
            {
                "id": "tracker",
                "label": "Tracker",
                "system": "tracker",
                "agent": agent,
                "collect": {"kind": "program", "ref": "mcp:mcp_example:list_prs"},
                "kinds": ["pr", "review_request", "issue"],
                "delta_minutes": 15,
            },
            {
                "id": "mail",
                "label": "Mail",
                "system": "inbox",
                "agent": agent,
                "collect": {"kind": "skill", "ref": "example-mail-skill"},
                "kinds": ["ask"],
                "delta_minutes": 30,
            },
        ],
        **changes,
    }


async def plan(service: PackageService, project_id: str, cfg: dict[str, Any]) -> Any:
    return await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": BOARD, "project_id": project_id, "action": "configure", "config": cfg}
        ),
    )


async def resources_of(env: PackageEnv, configuration_id: str) -> dict[str, str]:
    async with env.factory() as db:
        return {
            row.resource_key: row.resource_id
            for row in await db.scalars(
                sa.select(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == configuration_id
                )
            )
        }


async def set_up(
    env: PackageEnv, project_id: str = PROJECT, cfg: dict[str, Any] | None = None
) -> tuple[str, dict[str, str]]:
    service = await make_service(env)
    review = await plan(service, project_id, cfg or config())
    result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
    assert result.status == "applied", result.model_dump_json()
    return result.configuration_id, await resources_of(env, result.configuration_id)


async def sql(
    env: PackageEnv, actor: ContentActor, ledger: str, statements: Any, **params: Any
) -> Any:
    args: dict[str, Any] = {"sources": {"w": ledger}, "sql": statements, "params": params}
    if any(
        not str(s).lstrip().upper().startswith(("SELECT", "WITH"))
        for s in (statements if isinstance(statements, list) else [statements])
    ):
        args["commit"] = "test"
    response = await controller_sql(
        args, actor=actor, factory=env.factory, store=env.store, call_id=uuid4().hex
    )
    data = json.loads(response.output)
    if response.is_error:
        raise AssertionError(data)
    return data


def agent(agent_id: str = ATLAS) -> ContentActor:
    return ContentActor(OWNER, agent_id, None, None)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_project_setup_creates_its_own_ledger_board_and_sweeps(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        async with env.factory() as db:
            await create_project(db, owner_email=OWNER, name="Second", project_id=SECOND)
            for agent_id in (ATLAS, BROOK):
                db.add(ProjectAgentRow(project_id=SECOND, agent_id=agent_id, added_by=OWNER))
            await db.commit()
        service = await make_service(env)
        foreign = config()
        foreign["sources"][1]["agent"] = BROOK
        with pytest.raises(PackageError):
            await plan(service, PROJECT, foreign)
        # A skill's program tool cannot run inside the collector program.
        nested_skill = config()
        nested_skill["sources"][0]["collect"]["ref"] = "skill:example-skill:list_prs"
        with pytest.raises(PackageError):
            await plan(service, PROJECT, nested_skill)

        # The review shows which agent the new scheduled sweep runs as, and when.
        review = await plan(service, PROJECT, config())
        ops = {op.resource_key: op for op in review.operations}
        sweep_summary = ops["sweep"].summary
        for key in ("schedule.full", "schedule.delta"):
            timing, agent_part = ops[key].summary.split(".")[0].split("), as ")
            assert f"{timing[:1].lower()}{timing[1:]}) as {agent_part}" in sweep_summary
        assert "atlas" in sweep_summary.lower()

        first, resources = await set_up(env)
        second, other = await set_up(env, SECOND)
        assert first != second
        for key in ("ledger", "board", "sweep", "schedule.full", "schedule.delta", "writer"):
            assert resources[key] and resources[key] != other[key]
        async with env.factory() as db:
            board = await db.scalar(
                sa.select(DeliverableRow).where(DeliverableRow.lineage_id == resources["board"])
            )
            assert board is not None and board.project_id == PROJECT
            grants = list(
                await db.scalars(
                    sa.select(ArtifactGrantRow).where(
                        ArtifactGrantRow.content_ref == resources["ledger"]
                    )
                )
            )
            assert [(g.agent_id, g.permission) for g in grants] == [(ATLAS, "write")]
            full = await db.get(Schedule, resources["schedule.full"])
            delta = await db.get(Schedule, resources["schedule.delta"])
            assert full and delta
            assert (full.cron_expr, full.timezone, full.precheck) == (
                "30 8 * * 1-5",
                "Europe/Prague",
                True,
            )
            assert (delta.cron_expr, delta.precheck, delta.trigger_lineages) == (
                "*/5 * * * *",
                True,
                [resources["ledger"]],
            )
            assert full.task_template["vars"] == {"ledger": resources["ledger"], "mode": "full"}
            assert full.agent_id == delta.agent_id == ATLAS
        workflow = await WorkflowRegistry(env.factory).get(
            resources["sweep"], owner_email=OWNER, project_id=PROJECT
        )
        assert workflow is not None
        # A request a quick run carries out is judged by the mode its plan reports.
        assert workflow.work == {"mode": "plan.mode"}
        collect = next(step for step in workflow.steps if step.name == "collect")
        assert set(collect.program.tools) == {
            "builtin:data_sql",
            "builtin:artifact_get_metadata",
            "mcp:mcp_example:list_prs",
        }
        settings = await sql(
            env,
            owner_actor(OWNER),
            resources["ledger"],
            "SELECT key, value FROM w.meta WHERE key IN ('agent', 'sources', 'workers')",
        )
        meta = {row["key"]: row["value"] for row in settings["rows"]}
        assert meta["agent"] == ATLAS
        assert [s["id"] for s in json.loads(meta["sources"])] == ["tracker", "mail"]
        assert json.loads(meta["workers"]) == [ATLAS]


ASSETS = Path(__file__).parents[2] / "cognis/system_skills/work-board"
# What every writer of the board's data runs last: pages read the focus it stores.
REFRESH = json.loads((ASSETS / "refresh.json").read_text())


def refreshing(statements: list[str], release: Path = ASSETS) -> list[str]:
    """A sweep step's batch followed by the refresh step the sweep runs after it (for
    releases that store the focus), its result rows kept last."""
    path = release / "refresh.json"
    if not path.exists():
        return statements
    end = len(statements)
    while end and statements[end - 1].lstrip().upper().startswith("SELECT"):
        end -= 1
    return statements[:end] + json.loads(path.read_text()) + statements[end:]


SWEEP = json.loads((ASSETS / "sweep.json").read_text())
OPEN = next(s for s in SWEEP["steps"] if s["name"] == "open")["tool_call"]["args"]["sql"]
# The merge step and the refresh step after it.
MERGE = refreshing(json.loads((ASSETS / "merge.json").read_text()))
PLAN = (ASSETS / "plan.sql").read_text()
STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, "
    "last_verified_at, evidence_line) VALUES ($sweep, $source, $key, 'tracker', $kind, "
    "'https://example.org/' || $key, $title, $status, coalesce(CAST($verified AS TIMESTAMPTZ), now()), "
    "'seen in a test')"
)
BOARD_ACTIONS = json.loads((ASSETS / "board.rich.json").read_text())["actions"]
DONE = BOARD_ACTIONS["done"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"][1]
READ = "SELECT key, lane, status, title, person_state FROM w.board_items ORDER BY key"


async def sweep(
    env: PackageEnv,
    ledger: str,
    rows: list[tuple[str, str, str, str, str]],
    read: list[str],
    sources: tuple[str, ...] = ("tracker", "mail"),
    key: str | None = None,
    verified: str | None = None,
) -> dict[str, Any]:
    """Run one full sweep's open, stage and merge SQL as the board agent."""
    sweep_id = "sw_" + uuid4().hex
    await sql(
        env,
        agent(),
        ledger,
        OPEN,
        sweep=sweep_id,
        mode="full",
        sources=json.dumps(list(sources)),
        key=key,
        request=None,
        run="full",
        reads="[]",
    )
    for source, key, kind, status, title in rows:
        await sql(
            env,
            agent(),
            ledger,
            STAGE,
            sweep=sweep_id,
            source=source,
            key=key,
            kind=kind,
            status=status,
            title=title,
            verified=verified,
        )
    for source in read:
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
            sweep=sweep_id,
            source=source,
        )
    return (await sql(env, agent(), ledger, MERGE, sweep=sweep_id))["rows"][0]


async def items(env: PackageEnv, ledger: str, read: str = READ) -> dict[str, tuple[Any, ...]]:
    rows = (await sql(env, owner_actor(OWNER), ledger, read))["rows"]
    return {
        row["key"]: (row["lane"], row["status"], row["title"], row["person_state"]) for row in rows
    }


async def log_count(env: PackageEnv, ledger: str) -> int:
    return (await sql(env, owner_actor(OWNER), ledger, "SELECT count(*) AS n FROM w.log"))["rows"][
        0
    ]["n"]


def board_blocks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Every block of the board's pages, nested ones (a page's columns and sections) too."""
    found: list[dict[str, Any]] = []
    pending = [block for page in payload["pages"] for block in page["blocks"]]
    while pending:
        block = pending.pop(0)
        found.append(block)
        pending.extend(block.get("blocks") or [])
    return found


async def board_rows(env: PackageEnv, ledger: str, block_id: str) -> dict[str, dict[str, Any]]:
    """The rows one item list of the board shows, with its English labels, by key."""
    labels = json.loads((ASSETS / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{q:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (ASSETS / "board.rich.json").read_text(),
    )
    payload = json.loads(raw.replace("${timezone}", "Europe/Prague"))
    block = next(b for b in board_blocks(payload) if b.get("id") == block_id)
    response = await controller_sql(
        {"sources": {"ledger": ledger}, "sql": block["rows"]["query"]},
        actor=owner_actor(OWNER),
        factory=env.factory,
        store=env.store,
        call_id=uuid4().hex,
    )
    data = json.loads(response.output)
    assert not response.is_error, data
    return {row["key"]: row for row in data["rows"]}


async def hero(env: PackageEnv, ledger: str) -> str:
    """The summary line under Your day (its fine print), with its English labels."""
    labels = json.loads((ASSETS / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{[qt]:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (ASSETS / "board.rich.json").read_text(),
    )
    payload = json.loads(raw.replace("${timezone}", "UTC"))
    block = next(b for page in payload["pages"] for b in page["blocks"] if b["type"] == "markdown")
    query = block["content"]["query"].replace("ledger.", "w.")
    rows = (await sql(env, owner_actor(OWNER), ledger, query))["rows"]
    (line,) = re.findall(r"<small>(.*)</small>", rows[0]["value"])
    # As read: without the Markdown escapes that keep source labels literal.
    return re.sub(r"\\(.)", r"\1", line)


async def test_an_abandoned_sweep_closed_after_a_good_read_is_no_gap(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]

        async def open_quick(sweep_id: str) -> None:
            await sql(
                env, agent(), ledger, OPEN, sweep=sweep_id, mode="delta",
                sources='["tracker", "mail"]', key=None, request=None, run="delta", reads="[]",
            )  # fmt: skip

        # A quick sweep stops before its merge; a full sweep then reads every source.
        await open_quick("sw_stuck")
        await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export"),
                ("mail", "inbox:m1", "ask", "unanswered", "Can you review?"),
            ],
            ["tracker", "mail"],
        )
        # The next quick sweep closes the stuck one: it read nothing, so it is no read.
        await open_quick("sw_next")
        closed = "SELECT abandoned FROM w.sweeps WHERE sweep_id = 'sw_stuck'"
        assert (await sql(env, agent(), ledger, closed))["rows"] == [{"abandoned": True}]
        health_sql = (
            "SELECT source, ok_at IS NOT NULL AS ok, gap_since FROM w.source_health ORDER BY source"
        )
        assert (await sql(env, agent(), ledger, health_sql))["rows"] == [
            {"source": "mail", "ok": True, "gap_since": None},
            {"source": "tracker", "ok": True, "gap_since": None},
        ]
        assert "could not be read" not in await hero(env, ledger)
        asks = await board_rows(env, ledger, "requests")
        assert asks["inbox:m1"]["stale"] is False

        # A quick sweep that started before the next full read and merged after it with
        # nothing read is older than that read: no gap either.
        await sweep(
            env,
            ledger,
            [("mail", "inbox:m1", "ask", "unanswered", "Can you review?")],
            ["tracker", "mail"],
        )
        await sql(env, agent(), ledger, MERGE, sweep="sw_next")
        late = "SELECT json_array_length(gaps) AS gaps FROM w.sweeps WHERE sweep_id = 'sw_next'"
        assert (await sql(env, agent(), ledger, late))["rows"] == [{"gaps": 2}]
        assert (await sql(env, agent(), ledger, health_sql))["rows"] == [
            {"source": "mail", "ok": True, "gap_since": None},
            {"source": "tracker", "ok": True, "gap_since": None},
        ]
        # A seed staged under the abandoned sweep's id is a seed: it never counts as a
        # read of the source.
        await sql(
            env, agent(), ledger, OPEN, sweep="sw_stuck", mode="seed",
            sources='["mail"]', key=None, request=None, run="delta", reads="[]",
        )  # fmt: skip
        reopened = "SELECT mode, abandoned FROM w.sweeps WHERE sweep_id = 'sw_stuck'"
        assert (await sql(env, agent(), ledger, reopened))["rows"] == [
            {"mode": "seed", "abandoned": None}
        ]


async def test_the_merge_prunes_quick_sweeps_that_changed_nothing(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        rows = [("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export")]

        async def quick(sweep_id: str, read: list[str]) -> None:
            await sql(
                env, agent(), ledger, OPEN, sweep=sweep_id, mode="delta",
                sources='["tracker", "mail"]', key=None, request=None, run="delta", reads="[]",
            )  # fmt: skip
            for source in read:
                await sql(
                    env, agent(), ledger, "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
                    sweep=sweep_id, source=source,
                )  # fmt: skip
            await sql(env, agent(), ledger, MERGE, sweep=sweep_id)

        await sweep(env, ledger, rows, ["tracker", "mail"])
        await quick("sw_clean1", ["tracker", "mail"])
        await quick("sw_clean2", ["tracker", "mail"])
        await quick("sw_failed", ["tracker"])
        # Five days pass, so also working ones.
        await sql(
            env, owner_actor(OWNER), ledger,
            [
                "UPDATE w.sweeps SET started_at = started_at - INTERVAL 5 DAY, finished_at = finished_at - INTERVAL 5 DAY",
                "UPDATE w.source_added SET added_at = added_at - INTERVAL 5 DAY",
                "UPDATE w.log SET \"at\" = \"at\" - INTERVAL 5 DAY",
            ],
        )  # fmt: skip
        health_sql = "SELECT source, ok_at, gap_since FROM w.source_health ORDER BY source"
        health = (await sql(env, agent(), ledger, health_sql))["rows"]
        await quick("sw_now", ["tracker"])

        sweeps_sql = "SELECT sweep_id, mode FROM w.sweeps ORDER BY started_at"
        kept = await sql(env, agent(), ledger, sweeps_sql)
        # The full sweep stays, and so does the last complete read of mail (sw_clean2)
        # and the failed read after it; sw_clean1, which changed nothing and was read
        # again later, goes.
        assert [r["sweep_id"] for r in kept["rows"]][1:] == ["sw_clean2", "sw_failed", "sw_now"]
        assert kept["rows"][0]["mode"] == "full"
        # What the board knows about mail stays the same.
        after = (await sql(env, agent(), ledger, health_sql))["rows"]
        assert after[0] == health[0] and after[0]["gap_since"] is not None
        logged = await sql(
            env, agent(), ledger, "SELECT kind, text FROM w.log WHERE kind = 'sweep'"
        )
        assert sorted(r["text"] for r in logged["rows"]) == [
            "delta: 0 new, 0 changed, 0 retired, gaps mail",
            "delta: 0 new, 0 changed, 0 retired, gaps mail",
            "full: 1 new, 0 changed, 0 retired",
        ]
        # Two refreshes of one item each of a source no sweep read since stopped two days
        # ago; only b was refreshed again, so only b's stuck refresh is superseded.
        await sql(
            env, owner_actor(OWNER), ledger,
            "INSERT INTO w.sweeps (sweep_id, mode, sources, item_key, started_at, finished_at, "
            "abandoned, new, changed, retired) VALUES "
            "('sw_stuck_a', 'delta', '[\"notes\"]', 'notes:a', now() - INTERVAL 2 DAY, now() - INTERVAL 2 DAY, true, 0, 0, 0), "
            "('sw_stuck_b', 'delta', '[\"notes\"]', 'notes:b', now() - INTERVAL 2 DAY, now() - INTERVAL 2 DAY, true, 0, 0, 0), "
            "('sw_item_b', 'delta', '[\"notes\"]', 'notes:b', now() - INTERVAL 1 DAY, now() - INTERVAL 1 DAY, NULL, 0, 0, 0)",
        )  # fmt: skip
        # Failed reads stay after the source reads completely again; the clean read
        # they followed goes.
        await quick("sw_later", ["tracker", "mail"])
        kept = await sql(env, agent(), ledger, sweeps_sql)
        ids = [r["sweep_id"] for r in kept["rows"]]
        assert "sw_stuck_a" in ids and "sw_stuck_b" not in ids
        assert [i for i in ids if not i.startswith(("sw_stuck", "sw_item"))][1:] == [
            "sw_failed",
            "sw_now",
            "sw_later",
        ]
        # Items and their history are never pruned.
        assert "tracker:a#1" in await items(env, ledger)


async def test_a_read_starts_again_when_its_scope_changes_between_two_pages(
    tmp_path: Path,
) -> None:
    """Pages of two scopes are no complete read: a cursor counts only for its own scope."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]

        async def rows(query: str) -> list[dict[str, Any]]:
            return (await sql(env, owner_actor(OWNER), ledger, query))["rows"]

        stored = await rows("SELECT value FROM w.meta WHERE key = 'sources'")
        sources = json.loads(stored[0]["value"])

        async def ask(scope: str | None, **more: str) -> None:
            changed = [{**s, "scope": scope, **more} if s["id"] == "mail" else s for s in sources]
            await sql(
                env, agent(), ledger, "UPDATE w.meta SET value = $v WHERE key = 'sources'",
                v=json.dumps(changed),
            )  # fmt: skip

        async def sweep(found: range, ok: bool = True, more: str | None = None) -> str | None:
            """A planned full sweep; returns the cursor it was told to continue."""
            plan = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
            sweep_id = plan["sweep_id"]
            await sql(
                env, agent(), ledger, OPEN, sweep=sweep_id, mode="full", key=None, request=None,
                sources=plan["sources"], run="full", reads=plan["reads"],
            )  # fmt: skip
            for n in found:
                await sql(
                    env, agent(), ledger, STAGE, sweep=sweep_id, source="mail", key=f"inbox:m{n}",
                    kind="ask", status="unanswered", title=f"Mail {n}", verified=None,
                )  # fmt: skip
            done = [
                "INSERT INTO w.stage_status VALUES ($sweep, 'tracker', true, NULL)",
                f"INSERT INTO w.stage_status VALUES ($sweep, 'mail', {str(ok).lower()}, NULL)",
            ]
            if more:
                done.append(f"INSERT INTO w.stage_cursors VALUES ($sweep, 'mail', '{more}')")
            await sql(env, agent(), ledger, done, sweep=sweep_id)
            await sql(env, agent(), ledger, MERGE, sweep=sweep_id)
            return next(s for s in json.loads(plan["skills"]) if s["id"] == "mail")["cursor"]

        async def gone() -> set[str]:
            return {r["key"] for r in await rows("SELECT key FROM w.links WHERE state = 'gone'")}

        await ask("all")
        await sweep(range(12))
        # A poor read misses four, which it only marks.
        await sweep(range(8))
        assert await gone() == set()

        # The next read stops after its first page. The scope then changes: the source
        # refuses a cursor of the old scope, so the read must not be told to continue it,
        # not even after a failed try.
        assert await sweep(range(8, 12), more="all-2") is None
        await ask("direct")
        assert await sweep(range(0), ok=False) is None
        # Its new first page ends early too; back to the old scope, it starts again.
        assert await sweep(range(2), more="direct-2") is None
        await ask("all")
        assert await sweep(range(6), more="all-2b") is None
        assert await gone() == set()
        # Unchanged, it continues. Its pages together found everything but one item, which
        # only the abandoned first read had seen.
        assert await sweep(range(6, 11)) == "all-2b"
        assert await gone() == {"inbox:m11"}

        # A read of only the new scope, over two pages, closes what is not in it at once.
        await ask("direct")
        assert await sweep(range(2), more="direct-2") is None
        assert await sweep(range(2, 4)) == "direct-2"
        assert await gone() == {f"inbox:m{n}" for n in range(4, 12)}

        # The same words in another setting are another question.
        await ask(None, key_rule="message|direct")
        assert await sweep(range(2), more="rule-2") is None
        await ask("direct", key_rule="message")
        assert await sweep(range(2), more="scope-2") is None


async def test_a_paged_read_merges_and_continues_on_the_next_sweep(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]

        async def start(run: str = "full") -> str:
            planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
            sweep_id = planned["sweep_id"]
            await sql(
                env, agent(), ledger, OPEN, sweep=sweep_id, mode=run,
                sources=planned["sources"], key=None, request=None, run=run,
                reads=planned["reads"],
            )  # fmt: skip
            return sweep_id

        async def full_sweep(
            rows: list[tuple[str, str]], cursor: str | None, sweep_id: str | None = None
        ) -> str:
            sweep_id = sweep_id or await start()
            for key, title in rows:
                await sql(
                    env, agent(), ledger, STAGE, sweep=sweep_id, source="mail", key=key,
                    kind="ask", status="unanswered", title=title, verified=None,
                )  # fmt: skip
            statements = [
                "INSERT INTO w.stage_status VALUES ($sweep, 'tracker', true, NULL)",
                "INSERT INTO w.stage_status VALUES ($sweep, 'mail', true, NULL)",
            ]
            if cursor:
                statements.append(
                    f"INSERT INTO w.stage_cursors VALUES ($sweep, 'mail', '{cursor}')"
                )
            await sql(env, agent(), ledger, statements, sweep=sweep_id)
            await sql(env, agent(), ledger, MERGE, sweep=sweep_id)
            return sweep_id

        async def one(query: str) -> dict[str, Any]:
            return (await sql(env, owner_actor(OWNER), ledger, query))["rows"][0]

        async def mail_read() -> dict[str, Any]:
            planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
            return next(s for s in json.loads(planned["skills"]) if s["id"] == "mail")

        # The first read stops at its page limit: what it read merges, the source reads
        # as partial (not complete, not a gap), and the next sweep continues it.
        first = await full_sweep([("inbox:m1", "First page")], cursor="page-2")
        assert set(await items(env, ledger)) == {"inbox:m1"}
        swept = await one(
            f"SELECT coverage, partial, gaps FROM w.sweeps WHERE sweep_id = '{first}'"
        )
        assert [json.loads(swept[k]) for k in ("coverage", "partial", "gaps")] == [
            ["tracker"],
            ["mail"],
            [],
        ]
        health = await one(
            "SELECT partial, paging, gap_since FROM w.source_health WHERE source = 'mail'"
        )
        assert health == {"partial": True, "paging": True, "gap_since": None}
        paged = await mail_read()
        assert (paged["cursor"], paged["since"], paged["read"], paged["pages"]) == (
            "page-2",
            None,
            "full",
            10,
        )

        # The next page moves the cursor on; the read keeps its since, mode and start.
        await full_sweep([("inbox:m2", "Second page")], cursor="page-3")
        paged = await mail_read()
        assert (paged["cursor"], paged["since"], paged["read"]) == ("page-3", None, "full")
        kept = await one("SELECT CAST(started_at AS VARCHAR) AS at, sweeps FROM w.cursors")
        began = await one(
            f"SELECT CAST(started_at AS VARCHAR) AS at FROM w.sweeps WHERE sweep_id = '{first}'"
        )
        assert kept == {"at": began["at"], "sweeps": 2}

        # A quick and a full sweep overlap, both continuing page-3. The one that merges
        # first reads the last page and completes the read; the other, though it also
        # ends its read, neither moves the cursor, counts its read as complete nor marks
        # the source's links verified.
        early = await start(run="delta")
        second = await full_sweep([("inbox:m3", "Last page")], cursor=None)
        verified = "SELECT key, CAST(last_verified_at AS VARCHAR) AS at FROM w.links WHERE source = 'mail' ORDER BY key"
        before = (await sql(env, owner_actor(OWNER), ledger, verified))["rows"]
        await full_sweep([], cursor=None, sweep_id=early)
        assert (await sql(env, owner_actor(OWNER), ledger, verified))["rows"] == before
        assert set(await items(env, ledger)) == {"inbox:m1", "inbox:m2", "inbox:m3"}
        swept = await one(f"SELECT coverage, partial FROM w.sweeps WHERE sweep_id = '{second}'")
        assert [json.loads(swept[k]) for k in ("coverage", "partial")] == [["mail", "tracker"], []]
        swept = await one(f"SELECT coverage, partial FROM w.sweeps WHERE sweep_id = '{early}'")
        assert [json.loads(swept[k]) for k in ("coverage", "partial")] == [["tracker"], ["mail"]]
        health = await one("SELECT paging FROM w.source_health WHERE source = 'mail'")
        assert health == {"paging": False}
        # The read after it starts from when the paged read began, so nothing that
        # changed meanwhile is missed.
        after = await mail_read()
        assert (after["cursor"], after["since"]) == (None, began["at"])

        # A sweep planned before another one changed the paged read never puts back its
        # own continuation: not over a newer cursor, and not after a whole paged read
        # began and ended meanwhile.
        loser = await start(run="delta")
        await full_sweep([], cursor="page-a")
        await full_sweep([], cursor="page-stale", sweep_id=loser)
        assert (await mail_read())["cursor"] == "page-a"
        await full_sweep([], cursor=None)
        loser = await start(run="delta")
        await full_sweep([], cursor="page-b")
        await full_sweep([], cursor=None)
        await full_sweep([], cursor="page-stale", sweep_id=loser)
        assert (await mail_read())["cursor"] is None

        # A quick sweep that reads everything new and finds nothing verifies the source's
        # open links, and their items with them.
        await full_sweep([(f"inbox:m{n}", "Open again") for n in (1, 2, 3)], cursor=None)
        quick = await start(run="delta")
        await sql(
            env, agent(), ledger,
            ["UPDATE w.sweeps SET reads = CAST(replace(CAST(reads AS VARCHAR), '\"full\"', "
             "'\"delta\"') AS JSON) WHERE sweep_id = $sweep"],
            sweep=quick,
        )  # fmt: skip
        await full_sweep([], cursor=None, sweep_id=quick)
        for_items = "SELECT id AS key, CAST(last_verified_at AS VARCHAR) AS at FROM w.items WHERE id LIKE 'inbox:%' ORDER BY id"
        began = await one(
            f"SELECT CAST(started_at AS VARCHAR) AS at FROM w.sweeps WHERE sweep_id = '{quick}'"
        )
        for read in (verified, for_items):
            rows = (await sql(env, owner_actor(OWNER), ledger, read))["rows"]
            assert [r["at"] for r in rows] == [began["at"]] * 3, read

        # A cursor the guard cannot use is refused.
        with pytest.raises(AssertionError, match="staged_cursor_invalid"):
            await sql(
                env, agent(), ledger,
                ["INSERT INTO w.stage_cursors VALUES ('sw_x', 'mail', 'a')",
                 "INSERT INTO w.stage_cursors VALUES ('sw_x', 'mail', 'b')"],
            )  # fmt: skip


async def test_a_sweep_merges_by_key_and_leaves_unread_sources_alone(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        first = await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export"),
                ("tracker", "tracker:a#2", "pr", "waiting_review", "Move tokens"),
                ("tracker", "tracker:a#3", "pr", "merged", "Already merged"),
                ("mail", "inbox:m1", "ask", "unanswered", "Can you review?"),
            ],
            ["tracker", "mail"],
        )
        assert (first["new"], first["changed"], first["retired"]) == (3, 0, 0)
        assert await items(env, ledger) == {
            "tracker:a#1": ("needs_you", "changes_requested", "Fix the export", None),
            "tracker:a#2": ("waiting", "waiting_review", "Move tokens", None),
            "inbox:m1": ("needs_you", "unanswered", "Can you review?", None),
        }

        # The same rows again: nothing is written but the sweep's own record.
        before = await log_count(env, ledger)
        again = await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export"),
                ("tracker", "tracker:a#2", "pr", "waiting_review", "Move tokens"),
            ],
            ["tracker"],
            ("tracker",),
        )
        assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)
        # The tracker's missing activity times were noted by the first sweep already.
        assert await log_count(env, ledger) == before + 1

        # A key missing from a read source and every row of an unread source stay as they are.
        gap = await sweep(
            env,
            ledger,
            [
                ("mail", "inbox:m1", "ask", "answered", "Can you review?"),
            ],
            ["tracker"],
        )
        assert json.loads(gap["gaps"]) == ["mail"]
        assert (await items(env, ledger))["inbox:m1"][0] == "needs_you"
        assert (await items(env, ledger))["tracker:a#2"][0] == "waiting"
        # The mail source read only part of its rows: the board line names it, its rows
        # are not dimmed. No curation ran, so both are not sorted yet: the change with
        # everything else, the ask with the requests.
        shown = await board_rows(env, ledger, "rest")
        asks = await board_rows(env, ledger, "requests")
        assert (shown["tracker:a#1"]["bucket"], asks["inbox:m1"]["bucket"]) == (
            "triage",
            "triage",
        )
        assert asks["inbox:m1"]["stale"] is False
        line = await hero(env, ledger)
        assert re.search(r"\[1 of 2 sources read \d\d:\d\d · Mail partial\]\(#sources\)$", line)
        # Nothing is decided yet, but two items are for the person: the line says so.
        assert line.startswith("0 to do · 0 next · 2 more for you"), line

        # Then the mail source is not read for days: its rows are dimmed and the summary
        # line says since when; every row still says how long it has been quiet.
        await sql(
            env, owner_actor(OWNER), ledger,
            [
                "UPDATE w.sweeps SET started_at = started_at - INTERVAL 5 DAY, finished_at = finished_at - INTERVAL 5 DAY",
                "UPDATE w.source_added SET added_at = added_at - INTERVAL 5 DAY",
            ],
        )  # fmt: skip
        await sweep(env, ledger, [], ["tracker"])
        assert re.search(
            r" · Mail not read since \d\d\.\d\d\. \d\d:\d\d\]\(#sources\)$", await hero(env, ledger)
        )
        shown = await board_rows(env, ledger, "rest")
        asks = await board_rows(env, ledger, "requests")
        assert shown["tracker:a#1"]["stale"] is False
        assert re.fullmatch(r"Tracker · a#1 · \d+ min idle", shown["tracker:a#1"]["source_label"])
        assert asks["inbox:m1"]["stale"] is True
        assert re.fullmatch(r"Mail · m1 · \d+ min idle", asks["inbox:m1"]["source_label"])

        # merged retires the row; a person's done hides it until it changes in its source.
        await sql(env, owner_actor(OWNER), ledger, [DONE], key="tracker:a#1")
        retired = await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export"),
                ("tracker", "tracker:a#2", "pr", "merged", "Move tokens"),
            ],
            ["tracker"],
            ("tracker",),
        )
        # The done row did not change in its source; only the merged row is written.
        assert (retired["changed"], retired["retired"]) == (0, 1)
        board = await items(env, ledger)
        assert board["tracker:a#2"][:2] == ("done", "merged")
        assert board["tracker:a#1"] == ("needs_you", "changes_requested", "Fix the export", "done")
        visible = "SELECT count(*) AS n FROM w.items WHERE id = 'tracker:a#1' AND (person_state IS NULL OR fingerprint IS DISTINCT FROM person_fingerprint)"
        assert (await sql(env, owner_actor(OWNER), ledger, visible))["rows"][0]["n"] == 0
        await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "approved_green", "Fix the export"),
            ],
            ["tracker"],
            ("tracker",),
        )
        assert (await sql(env, owner_actor(OWNER), ledger, visible))["rows"][0]["n"] == 1

        # A sweep that observed the source before the last merge does not undo it.
        stale = await sweep(
            env,
            ledger,
            [("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export")],
            ["tracker"],
            ("tracker",),
            verified="2020-01-01 00:00:00+00",
        )
        assert stale["changed"] == 0
        assert (await items(env, ledger))["tracker:a#1"][1] == "approved_green"

        # A sweep that confirms an unchanged state still counts as the newest observation.
        for status, verified in (
            ("waiting_review", "2021-01-01 00:00:00+00"),
            ("waiting_review", "2023-01-01 00:00:00+00"),
            ("merged", "2022-01-01 00:00:00+00"),
        ):
            await sweep(
                env,
                ledger,
                [("tracker", "tracker:a#7", "pr", status, "Confirmed open")],
                ["tracker"],
                ("tracker",),
                verified=verified,
            )
        assert (await items(env, ledger))["tracker:a#7"][:2] == ("waiting", "waiting_review")

        # First seen already merged: still not on the board when an older sweep that
        # saw it open arrives later.
        for status, verified in (
            ("merged", "2023-01-01 00:00:00+00"),
            ("draft", "2022-01-01 00:00:00+00"),
        ):
            await sweep(
                env,
                ledger,
                [("tracker", "tracker:a#8", "pr", status, "Closed before we looked")],
                ["tracker"],
                ("tracker",),
                verified=verified,
            )
        assert "tracker:a#8" not in await items(env, ledger)

        # Refreshing one item merges only that key, whatever else the source returns.
        await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "pr", "merged", "Fix the export"),
                ("tracker", "tracker:a#5", "pr", "draft", "Not asked for"),
            ],
            ["tracker"],
            ("tracker",),
            key="tracker:a#1",
        )
        board = await items(env, ledger)
        assert board["tracker:a#1"][:2] == ("done", "merged")
        assert "tracker:a#5" not in board


async def test_sweep_health_names_the_collector_that_gives_no_activity_time(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        dated = (
            "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, "
            "last_verified_at, last_activity_at) SELECT sweep_id, 'mail', 'inbox:m1', 'mail', "
            "'ask', 'Can you review?', 'unanswered', now(), TIMESTAMPTZ '2026-01-05 09:00:00+00' "
            "FROM w.sweeps WHERE finished_at IS NULL"
        )
        rows = [
            ("tracker", "tracker:a#1", "pr", "changes_requested", "Fix the export"),
            ("tracker", "tracker:a#2", "pr", "waiting_review", "Move tokens"),
            ("tracker", "tracker:a#3", "pr", "merged", "Already merged"),
        ]

        async def full_sweep() -> str:
            sweep_id = "sw_" + uuid4().hex
            await sql(
                env, agent(), ledger, OPEN, sweep=sweep_id, mode="full",
                sources=json.dumps(["tracker", "mail"]), key=None, request=None, run="full", reads="[]",
            )  # fmt: skip
            for source, key, kind, status, title in rows:
                await sql(
                    env, agent(), ledger, STAGE, sweep=sweep_id, source=source, key=key,
                    kind=kind, status=status, title=title, verified=None,
                )  # fmt: skip
            await sql(env, agent(), ledger, dated)
            for source in ("tracker", "mail"):
                await sql(
                    env, agent(), ledger,
                    "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
                    sweep=sweep_id, source=source,
                )  # fmt: skip
            await sql(env, agent(), ledger, MERGE, sweep=sweep_id)
            return sweep_id

        async def notes() -> list[str]:
            found = await sql(
                env, owner_actor(OWNER), ledger,
                "SELECT text FROM w.log WHERE kind = 'gap' ORDER BY \"at\"",
            )  # fmt: skip
            return [row["text"] for row in found["rows"]]

        first = await full_sweep()
        # The tracker gave no activity time for its two open items (the merged one is
        # not open); the mail row had one, so mail has nothing to report.
        expected = {
            "check": "last_activity_missing",
            "source": "tracker",
            "count": 2,
            "keys": ["tracker:a#1", "tracker:a#2"],
        }
        recorded = await sql(
            env, owner_actor(OWNER), ledger,
            "SELECT CAST(checks AS VARCHAR) AS checks FROM w.sweeps WHERE sweep_id = $sweep",
            sweep=first,
        )  # fmt: skip
        assert json.loads(recorded["rows"][0]["checks"]) == [expected]
        health = await sql(
            env, owner_actor(OWNER), ledger,
            "SELECT source, CAST(checks AS VARCHAR) AS checks FROM w.source_health",
        )  # fmt: skip
        assert {r["source"]: json.loads(r["checks"]) for r in health["rows"]} == {
            "tracker": [expected],
            "mail": [],
        }
        assert await notes() == ["tracker: last_activity_missing on 2 open items"]

        # The same finding again is not noted twice; a changed count is.
        await full_sweep()
        assert len(await notes()) == 1
        rows.append(("tracker", "tracker:a#4", "issue", "open", "Rotate the keys"))
        await full_sweep()
        assert (await notes())[1:] == ["tracker: last_activity_missing on 3 open items"]


async def test_the_guard_keeps_the_ledger_append_only_and_columns_owned(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        await sweep(env, ledger, [("tracker", "tracker:a#1", "pr", "draft", "Draft")], ["tracker"])
        refused = {
            "items are never deleted": "DELETE FROM w.items WHERE id = 'tracker:a#1'",
            "links are never deleted": "DELETE FROM w.links WHERE key = 'tracker:a#1'",
            "unknown status of a link": [
                "UPDATE w.links SET state = 'shipped' WHERE key = 'tracker:a#1'",
                "UPDATE w.items SET swept_at = now() WHERE id = 'tracker:a#1'",
            ],
            "does not match its links": "UPDATE w.items SET lane = 'needs_you', swept_at = now() WHERE id = 'tracker:a#1'",
            "evidence for unknown item": "INSERT INTO w.evidence VALUES ('tracker:zz', 'tracker', NULL, now(), 'x')",
            "the sweep must not change person columns": (
                "UPDATE w.items SET person_state = 'done', swept_at = now() WHERE id = 'tracker:a#1'"
            ),
        }
        # A source may collect only kinds the presets or the setup know.
        refused["source mail: unknown kind chore"] = (
            "UPDATE w.meta SET value = replace(value, '\"ask\"', '\"chore\"') WHERE key = 'sources'"
        )
        for problem, statement in refused.items():
            with pytest.raises(AssertionError, match=problem):
                await sql(env, agent(), ledger, statement)
        # A person's action that also moves a swept time is refused.
        with pytest.raises(AssertionError, match="must not change collected columns"):
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                [DONE.replace("SET ", "SET last_verified_at = now() - INTERVAL 1 DAY, ", 1)],
                key="tracker:a#1",
            )
        # Another agent's write to collected columns, even with write access, is refused.
        with pytest.raises(AssertionError, match="only the setup agent"):
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "UPDATE w.items SET title = 'Renamed', swept_at = now() WHERE id = 'tracker:a#1'",
            )


async def test_a_quick_sweep_plans_only_due_sources_in_working_hours(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]

        async def due() -> tuple[int, list[str]]:
            row = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
            return row["due"], json.loads(row["sources"])

        async def hours(days: list[int]) -> None:
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "UPDATE w.meta SET value = $hours WHERE key = 'hours'",
                hours=json.dumps({"days": days, "start": "00:00", "end": "23:59"}),
            )

        await hours([1, 2, 3, 4, 5, 6, 7])
        assert await due() == (2, ["mail", "tracker"])
        await sweep(env, ledger, [], ["tracker", "mail"])
        assert await due() == (0, [])
        # 20 minutes later the 15-minute program source is due again, the skill source is not.
        await sql(
            env, agent(), ledger, "UPDATE w.sweeps SET started_at = started_at - INTERVAL 20 MINUTE"
        )
        assert await due() == (1, ["tracker"])
        # Refreshing one item is not a read of its source: the source stays due.
        await sweep(env, ledger, [], ["tracker"], ("tracker",), key="tracker:a#1")
        assert await due() == (1, ["tracker"])
        await sql(
            env, agent(), ledger, "UPDATE w.sweeps SET started_at = started_at - INTERVAL 20 MINUTE"
        )
        assert await due() == (2, ["mail", "tracker"])
        today = (
            await sql(env, agent(), ledger, "SELECT isodow(timezone('Europe/Prague', now())) AS d")
        )["rows"][0]["d"]
        await hours([day for day in range(1, 8) if day != today])
        # Outside working hours no agent collects; the program source keeps its cadence.
        assert await due() == (1, ["tracker"])
        # A full sweep ignores working hours.
        full = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        assert json.loads(full["sources"]) == ["mail", "tracker"]


async def test_a_source_is_late_by_its_own_rhythm(tmp_path: Path) -> None:
    """When a source counts as not read: after three of the intervals at which it is really
    read, of the time in which it is read, also over a night when the clock changes."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        sources = [
            {"id": "signals", "collect": {"kind": "program"}, "delta_minutes": 5},
            {"id": "tracker", "collect": {"kind": "program"}, "delta_minutes": 60},
            # An agent reads it, so every 30 minutes at most, whatever it asks for.
            {"id": "mail", "collect": {"kind": "skill"}, "delta_minutes": 10},
            {"id": "papers", "collect": {"kind": "skill"}, "delta_minutes": 240},
        ]

        async def late(
            read_at: str,
            zone: str = "Europe/Prague",
            days: Sequence[int] = (1, 2, 3, 4, 5),
            start: str = "08:00",
            end: str = "17:00",
        ) -> dict[str, str]:
            """When each source is late (UTC) after it was read at this time."""
            result = await sql(
                env,
                owner_actor(OWNER),
                ledger,
                [
                    "UPDATE w.meta SET value = $sources WHERE key = 'sources'",
                    "UPDATE w.meta SET value = $hours WHERE key = 'hours'",
                    "UPDATE w.meta SET value = $zone WHERE key = 'timezone'",
                    "DELETE FROM w.sweeps",
                    "DELETE FROM w.source_added",
                    "INSERT INTO w.sweeps (sweep_id, mode, sources, coverage, started_at, finished_at) "
                    "SELECT 'sw', 'full', $ids, $ids, CAST($read AS TIMESTAMPTZ), CAST($read AS TIMESTAMPTZ)",
                    "SELECT source, strftime(timezone('UTC', overdue_at), '%a %d %H:%M') AS late "
                    "FROM w.source_health",
                ],
                sources=json.dumps(
                    [{**s, "system": s["id"], "agent": ATLAS, "kinds": []} for s in sources]
                ),
                hours=json.dumps({"days": list(days), "start": start, "end": end}),
                zone=zone,
                ids=json.dumps([source["id"] for source in sources]),
                read=read_at,
            )
            return {row["source"]: row["late"] for row in result["rows"]}

        # A Wednesday morning, 09:00 in Prague; then a Friday near the end of the hours.
        assert await late("2026-01-07T08:00:00Z") == {
            "signals": "Wed 07 08:30",
            "tracker": "Wed 07 11:00",
            "mail": "Wed 07 09:30",
            # Eight hours of Wednesday, then four of Thursday.
            "papers": "Thu 08 11:00",
        }
        friday = await late("2026-01-09T15:30:00Z")
        # Half an hour of Friday, then an hour of Monday.
        assert (friday["mail"], friday["papers"]) == ("Mon 12 08:00", "Tue 13 09:30")
        # Working hours shorter than the three intervals add up over the days.
        assert (await late("2026-01-07T07:30:00Z", end="09:00"))["mail"] == "Thu 08 08:00"

        # The clock goes back at 02:00 that Sunday: 01:45 comes twice, and both hours count.
        sunday = {"zone": "America/New_York", "days": [7], "start": "01:00"}
        back = await late("2026-11-01T05:45:00Z", **sunday, end="03:00")
        assert (back["signals"], back["mail"]) == ("Sun 01 06:15", "Sun 01 07:15")
        # It goes forward at 02:00: the hour that does not exist counts for nothing.
        forward = await late("2026-03-08T06:30:00Z", **sunday, end="04:30")
        assert (forward["signals"], forward["mail"]) == ("Sun 08 07:00", "Sun 08 08:00")


async def test_only_a_read_or_its_removal_ends_the_wait_for_a_new_source(tmp_path: Path) -> None:
    """A source nobody ever read counts from when it was added, whatever the setup changes."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        configuration_id, resources = await set_up(env)
        ledger = resources["ledger"]
        service = await make_service(env)

        async def change(cfg: dict[str, Any]) -> None:
            review = await service.create_plan(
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
            result = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
            assert result.status == "applied", result.model_dump_json()

        async def unread() -> list[str]:
            found = await sql(
                env,
                agent(),
                ledger,
                "SELECT source FROM w.source_health WHERE gap_since IS NOT NULL ORDER BY source",
            )
            return [row["source"] for row in found["rows"]]

        assert await unread() == []
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "UPDATE w.source_added SET added_at = added_at - INTERVAL 20 DAY",
        )
        assert await unread() == ["mail", "tracker"]
        # Another setting, or the source's own label, is no read.
        changed = config(owners=["me@example.org"])
        changed["sources"][0]["label"] = "Code"
        await change(changed)
        assert await unread() == ["mail", "tracker"]
        # Out of the setup it is nobody's to read; added again, it counts from then.
        await change(config(sources=config()["sources"][1:]))
        assert await unread() == ["mail"]
        await change(config())
        assert await unread() == ["mail"]


async def test_a_ledger_commit_by_the_board_agent_wakes_an_open_board_view(tmp_path: Path) -> None:
    """G5: a sweep's commit reaches the reader's live view through document_changed."""
    import asyncio

    from cognis.core.document_watches import DocumentWatches
    from cognis.core.events import EventBus
    from cognis.core.lineage_events import LineageEvents
    from cognis.models.rich_data import WatchDocument

    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        bus = EventBus()
        publisher = LineageEvents(bus, "work-board-test")
        env.factory.configure(info={**env.factory.kw.get("info", {}), "lineage_events": publisher})
        watches = DocumentWatches(env.factory, bus, env.store)
        messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def board() -> Any:
            async with env.factory() as db:
                return await db.scalar(
                    sa.select(DeliverableRow)
                    .where(DeliverableRow.lineage_id == resources["board"])
                    .order_by(DeliverableRow.revision.desc())
                    .limit(1)
                )

        async def send(message: dict[str, Any]) -> None:
            messages.put_nowait(message)

        try:
            await watches.watch(
                "reader",
                WatchDocument(view_id="board", deliverable_id=resources["board"], mode="follow"),
                board,
                send,
            )
            first = await asyncio.wait_for(messages.get(), 10)
            assert first["type"] == "document_changed" and not first.get("unavailable")
            before = first["heads"][resources["ledger"]]

            await sweep(
                env,
                resources["ledger"],
                [("tracker", "tracker:a#1", "pr", "draft", "Draft")],
                ["tracker"],
            )

            while True:
                changed = await asyncio.wait_for(messages.get(), 10)
                if changed["heads"][resources["ledger"]] != before:
                    break
            assert changed["type"] == "document_changed"
            assert changed["lineage_id"] == resources["board"]
        finally:
            await watches.close()
            await publisher.close()


# Values staged from a JSON source arrive as JSON: '"tracker:a#1"', not 'tracker:a#1'.
STAGE_JSON = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, owner, "
    "waiting_on, last_verified_at) VALUES (to_json($sweep), to_json($source), to_json($key), "
    "to_json('tracker'), to_json($kind), to_json($title), to_json($status), to_json($owner), "
    "to_json($waiting_on), now())"
)


async def json_sweep(
    env: PackageEnv,
    ledger: str,
    rows: list[dict[str, Any]],
    read: tuple[str, ...] = ("tracker",),
    release: Path = ASSETS,
) -> dict[str, Any]:
    """Run one full sweep whose rows are staged as JSON values, with a release's SQL."""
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
        sources=json.dumps(list(read)),
        key=None,
        request=None,
        run="full",
        reads="[]",
    )
    for row in rows:
        await sql(
            env,
            agent(),
            ledger,
            STAGE_JSON,
            sweep=sweep_id,
            **{
                "source": "tracker",
                "kind": "pr",
                "title": "Item",
                "owner": None,
                "waiting_on": None,
                **row,
            },
        )
    for source in read:
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_status VALUES ($sweep, $source, true, NULL)",
            sweep=sweep_id,
            source=source,
        )
    merge = refreshing(json.loads((release / "merge.json").read_text()), release)
    return (await sql(env, agent(), ledger, merge, sweep=sweep_id))["rows"][0]


async def test_the_setup_sets_the_vocabulary_owners_and_key_prefixes(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = config(
            lanes=[
                {
                    "kind": "pr",
                    "status": "draft",
                    "lane": "needs_you",
                    "reason": "decision_pending",
                },
                {"kind": "pr", "status": "parked", "lane": "watch"},
                {"kind": "pr", "status": "queued", "lane": "waiting"},
                # The setup's own pair keeps its lane without a reason; it waits in
                # triage until a curation judges it.
                {"kind": "pr", "status": "idle", "lane": "needs_you"},
            ],
            owners=["dev-alice"],
            owner_statuses=["pr/queued"],
        )
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        alice = {"status": "waiting_review", "owner": "dev-alice"}
        rows = [
            # An override of a default pair, and a pair the setup added.
            {"key": "tracker:a#1", "status": "draft"},
            {"key": "tracker:a#4", "status": "parked"},
            # Waiting, owned by the person, nobody else named, but active today: not
            # their move yet (it is after two idle working days, see the chase test).
            {"key": "tracker:a#2", **alice},
            {"key": "tracker:a#3", "status": "waiting_review", "owner": "dev-bob"},
            # The person's own PR waiting for someone else's review stays waiting.
            {"key": "tracker:a#5", **alice, "waiting_on": "dev-bob"},
            {"key": "tracker:a#6", **alice, "waiting_on": "dev-alice"},
            # A status the setup declares as the owner's move, whoever it names.
            {
                "key": "tracker:a#7",
                "status": "queued",
                "owner": "dev-alice",
                "waiting_on": "dev-bob",
            },
            # Every kind has `unknown`, in watch.
            {"key": "tracker:a#8", "status": "unknown"},
            {"key": "tracker:a#9", "status": "idle"},
        ]
        first = await json_sweep(env, ledger, rows)
        assert first["new"] == 9
        lanes = {key: row[0] for key, row in (await items(env, ledger)).items()}
        assert lanes == {
            "tracker:a#1": "needs_you",
            "tracker:a#2": "waiting",
            "tracker:a#3": "waiting",
            "tracker:a#4": "watch",
            "tracker:a#5": "waiting",
            "tracker:a#6": "needs_you",
            "tracker:a#7": "needs_you",
            "tracker:a#8": "watch",
            "tracker:a#9": "needs_you",
        }
        focus = await sql(
            env, agent(), ledger, "SELECT bucket FROM w.board_focus WHERE id = 'tracker:a#9'"
        )
        assert focus["rows"] == [{"bucket": "triage"}]
        # JSON-typed rows match their items: the same rows again change nothing.
        again = await json_sweep(env, ledger, rows)
        assert (again["new"], again["changed"]) == (0, 0)

        # A key without the source's prefix, or a pair outside the vocabulary, is refused.
        with pytest.raises(AssertionError, match="must start with tracker:"):
            await json_sweep(env, ledger, [{"key": "other:a#9", "status": "draft"}])
        with pytest.raises(AssertionError, match="shipped"):
            await json_sweep(env, ledger, [{"key": "tracker:a#9", "status": "shipped"}])

        # A changed vocabulary moves the items the next sweep sees again.
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "UPDATE w.meta SET value = $lanes WHERE key = 'lanes'",
            lanes=json.dumps(
                [
                    {"kind": "pr", "status": "parked", "lane": "watch"},
                    {"kind": "pr", "status": "queued", "lane": "waiting"},
                    {"kind": "pr", "status": "idle", "lane": "watch"},
                ]
            ),
        )
        await json_sweep(env, ledger, rows)
        assert (await items(env, ledger))["tracker:a#1"][0] == "watch"


async def test_a_smaller_profile_only_reads_sources_quickly_or_in_full(tmp_path: Path) -> None:
    """The steps that collect get the profile, judging and the recap do not, and the
    schedules of an existing board stay the same ones."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service = await make_service(env)
        review = await plan(service, PROJECT, config())
        applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert applied.status == "applied", applied.model_dump_json()
        resources = await resources_of(env, applied.configuration_id)
        async with env.factory() as db:
            (await db.get(Agent, ATLAS)).agent_profiles = {"light": {}}
            await db.commit()

        async def profiles() -> dict[str, str]:
            workflow = await WorkflowRegistry(env.factory).get(
                resources["sweep"], owner_email=OWNER, project_id=PROJECT
            )
            assert workflow is not None
            return {s.name: s.agent_profile_id for s in workflow.steps if s.agent_profile_id}

        assert await profiles() == {}
        for chosen, expected in (
            ({"quick_reading_profile_id": "light"}, {"skills": "light", "enrich": "light"}),
            ({"full_reading_profile_id": "light"}, {"skills_full": "light"}),
            ({}, {}),
        ):
            review = await service.create_plan(
                OWNER,
                PackagePlanRequest(
                    package_id=BOARD,
                    configuration_id=applied.configuration_id,
                    action="configure",
                    config={**config(), **chosen},
                ),
            )
            switched = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
            assert switched.status == "applied", switched.model_dump_json()
            assert await profiles() == expected
            assert await resources_of(env, applied.configuration_id) == resources


async def test_sources_whose_keys_could_collide_are_refused(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service = await make_service(env)
        overlapping = config()
        overlapping["sources"][1]["key_prefix"] = "tracker:a"
        review = await plan(service, PROJECT, overlapping)
        applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert applied.status == "failed"
        assert "data_rejected" in {r.error_code for r in applied.operation_results}


async def test_a_seed_waits_for_its_request_and_does_not_move_the_cursor(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        seed = "seed_export"
        await sql(
            env,
            agent(),
            ledger,
            STAGE_JSON,
            sweep=seed,
            source="tracker",
            key="tracker:a#7",
            kind="pr",
            title="From the export",
            status="draft",
            owner=None,
            waiting_on=None,
        )
        # A scheduled sweep between staging and the request keeps the seed's rows.
        await json_sweep(env, ledger, [{"key": "tracker:a#1", "status": "draft"}])
        live = await sql(
            env, agent(), ledger, "SELECT CAST(max(started_at) AS VARCHAR) AS at FROM w.sweeps"
        )
        sweep_now = BOARD_ACTIONS["sweep_now"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=seed)

        planned = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
        assert (planned["mode"], planned["sweep_id"], planned["sources"]) == (
            "seed",
            seed,
            '["tracker"]',
        )
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=seed,
            mode="seed",
            sources=planned["sources"],
            key=None,
            request=planned["request"],
            run="delta",
            reads=planned["reads"],
        )
        merged = (await sql(env, agent(), ledger, MERGE, sweep=seed))["rows"][0]
        assert merged["new"] == 1
        # The next live read of the source starts where the last live read did.
        full = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        tracker = next(p for p in json.loads(full["programs"]) if p["id"] == "tracker")
        assert tracker["since"] == live["rows"][0]["at"]


async def test_a_program_whose_args_fix_its_mode_reads_in_that_mode(tmp_path: Path) -> None:
    """The tool gets its fixed args.mode, so a full sweep records that read: a changes
    only read never counts as complete and retires nothing."""
    cfg = config()
    cfg["sources"][0]["collect"]["args"] = {"mode": "delta"}
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=cfg)
        planned = (await sql(env, agent(), resources["ledger"], PLAN, mode="full"))["rows"][0]
        reads = {r["id"]: r["read"] for r in json.loads(planned["reads"])}
        assert reads == {"tracker": "delta", "mail": "full"}

        # Fixed to a time or to one item, the read is not complete either.
        for args, read in (({"since": "2026-01-05"}, "delta"), ({"key": "a#7"}, "item")):
            cfg["sources"][0]["collect"]["args"] = {"mode": "full", **args}
            _, other = await set_up(env, cfg=cfg)
            planned = (await sql(env, agent(), other["ledger"], PLAN, mode="full"))["rows"][0]
            assert {r["id"]: r["read"] for r in json.loads(planned["reads"])}["tracker"] == read


async def test_a_merged_sweep_is_never_reopened_or_overwritten(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        seed = "seed_export"

        async def stage(key: str) -> None:
            await sql(
                env, agent(), ledger, STAGE_JSON, sweep=seed, source="tracker", key=key,
                kind="pr", title="From the export", status="draft", owner=None, waiting_on=None,
            )  # fmt: skip

        await stage("tracker:a#7")
        sweep_now = BOARD_ACTIONS["sweep_now"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=seed)
        planned = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
        await sql(
            env, agent(), ledger, OPEN, sweep=seed, mode="seed", sources=planned["sources"],
            key=None, request=planned["request"], run="delta", reads="[]",
        )  # fmt: skip
        assert (await sql(env, agent(), ledger, MERGE, sweep=seed))["rows"][0]["new"] == 1
        recorded = "SELECT CAST(finished_at AS VARCHAR) AS at, new, changed FROM w.sweeps WHERE sweep_id = 'seed_export'"
        before = (await sql(env, agent(), ledger, recorded))["rows"]

        # Rows staged again under the merged id are refused, and so is the person's
        # request to sweep them.
        with pytest.raises(AssertionError, match="staged_sweep_merged"):
            await stage("tracker:a#8")
        with pytest.raises(AssertionError, match="error_seed_merged"):
            await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=seed)
        # A sweep opened again under the merged id leaves its record, and its merge
        # is refused before it changes anything.
        await sql(
            env, agent(), ledger, OPEN, sweep=seed, mode="seed", sources='["tracker"]',
            key=None, request=None, run="again", reads="[]",
        )  # fmt: skip
        assert (await sql(env, agent(), ledger, recorded))["rows"] == before
        with pytest.raises(AssertionError, match="staged_sweep_merged"):
            await sql(env, agent(), ledger, MERGE, sweep=seed)

        # A request for it written by hand is dropped with its check; the quick sweep
        # runs as one and the merged sweep keeps what it recorded.
        await sql(
            env, owner_actor(OWNER), ledger,
            "INSERT INTO w.meta VALUES ('request', '{\"mode\": \"seed\", \"sweep_id\": \"seed_export\"}')",
        )  # fmt: skip
        quick = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
        assert (quick["mode"], quick["request"]) == ("delta", None)
        await sql(
            env, agent(), ledger, OPEN, sweep=quick["sweep_id"], mode="delta",
            sources=quick["sources"], key=None, request=None, run="delta", reads="[]",
        )  # fmt: skip
        assert (await sql(env, agent(), ledger, recorded))["rows"] == before
        logged = await sql(
            env, agent(), ledger,
            "SELECT text FROM w.log WHERE kind = 'request_ignored' ORDER BY \"at\"",
        )  # fmt: skip
        assert logged["rows"] == [{"text": "request_sweep_merged"}]
        left = await sql(
            env, agent(), ledger, "SELECT count(*) AS n FROM w.meta WHERE key = 'request'"
        )
        assert left["rows"] == [{"n": 0}]


@pytest.mark.parametrize(
    "request_value",
    [
        "not json",
        '["full"]',
        '{"mode": "everything"}',
        '{"mode": "item"}',
        '{"tries": "x"}',
        '{"mode": "full", "source": "nowhere"}',
        '{"mode": "item", "key": []}',
    ],
)
async def test_a_malformed_sweep_request_is_dropped_and_never_blocks_quick_sweeps(
    tmp_path: Path, request_value: str
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        await sql(
            env, owner_actor(OWNER), ledger, "INSERT INTO w.meta VALUES ('request', $value)",
            value=request_value,
        )  # fmt: skip
        for _ in range(2):
            planned = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
            assert (planned["mode"], planned["request"]) == ("delta", None)
            await sql(
                env, agent(), ledger, OPEN, sweep=planned["sweep_id"], mode="delta",
                sources=planned["sources"], key=None, request=None, run="delta", reads="[]",
            )  # fmt: skip
            await sql(env, agent(), ledger, MERGE, sweep=planned["sweep_id"])
        logged = await sql(
            env, agent(), ledger, "SELECT text FROM w.log WHERE kind = 'request_ignored'"
        )
        assert logged["rows"] == [{"text": "request_invalid"}]
        # The person's next request runs as usual.
        sweep_now = BOARD_ACTIONS["sweep_now"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=None)
        assert (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]["mode"] == "full"


async def test_sweep_now_survives_a_sweep_that_fails_before_its_merge(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        sweep_now = BOARD_ACTIONS["sweep_now"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=None)

        async def take() -> dict[str, Any]:
            """A quick sweep's plan, then its open (the merge never runs)."""
            planned = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"][0]
            await sql(
                env, agent(), ledger, OPEN, sweep=planned["sweep_id"], mode=planned["mode"],
                sources=planned["sources"], key=planned["key"], request=planned["request"],
                run="delta", reads=planned["reads"],
            )  # fmt: skip
            return planned

        # The requested full sweep fails after it opened: the next quick sweep runs it
        # again, once; then the request no longer turns quick sweeps into full ones.
        first = await take()
        assert first["mode"] == "full"
        assert json.loads(first["sources"]) == ["mail", "tracker"]
        # The full schedule's own sweep, meanwhile, leaves the request alone.
        scheduled = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        assert scheduled["request"] is None
        await sql(
            env, agent(), ledger, OPEN, sweep=scheduled["sweep_id"], mode="full",
            sources=scheduled["sources"], key=None, request=None, run="full", reads="[]",
        )  # fmt: skip
        await sql(env, agent(), ledger, MERGE, sweep=scheduled["sweep_id"])
        assert (await take())["mode"] == "full"
        assert (await take())["mode"] == "delta"

        async def pending() -> int:
            left = await sql(
                env, agent(), ledger, "SELECT count(*) AS n FROM w.meta WHERE key = 'request'"
            )
            return left["rows"][0]["n"]

        # A new request runs; the merge of a sweep that took an older request keeps it,
        # the merge of its own sweep settles it.
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=None)
        older = await take()
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=None)
        await sql(env, agent(), ledger, MERGE, sweep=older["sweep_id"])
        assert await pending() == 1
        planned = await take()
        assert planned["mode"] == "full"
        await sql(env, agent(), ledger, MERGE, sweep=planned["sweep_id"])
        assert await pending() == 0
        assert (await take())["mode"] == "delta"

        # A seed whose first sweep failed after it opened is merged by the retry.
        seed = "seed_retry"
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, "
            "status, last_verified_at, evidence_line) VALUES ($seed, 'tracker', 'tracker:s#1', "
            "'tracker', 'pr', 'https://example.org/s1', 'Seeded', 'draft', now(), 'an export')",
            seed=seed,
        )
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=seed)
        assert (await take())["sweep_id"] == seed
        retry = await take()
        assert (retry["mode"], retry["sweep_id"]) == ("seed", seed)
        # Both tries failed; ordinary sweeps keep the seed's rows, so the person can
        # request it again and its merge adds them.
        assert (await take())["mode"] == "delta"
        await sql(env, owner_actor(OWNER), ledger, sweep_now, seed=seed)
        assert (await take())["sweep_id"] == seed
        assert (await sql(env, agent(), ledger, MERGE, sweep=seed))["rows"][0]["new"] == 1
        assert await pending() == 0


ALERTS = {
    "alerts": [
        {"id": 1, "name": "Disk full", "severity": "critical"},
        {"id": 2, "name": "Slow replies", "severity": "warning"},
    ]
}
TRANSFORM = (
    "SELECT 'alerts:' || (a->>'id') AS key, 'alert' AS kind, a->>'name' AS title, "
    "CASE a->>'severity' WHEN 'critical' THEN 'firing_critical' ELSE 'firing_warning' END AS status "
    "FROM (SELECT unnest(from_json(data->'alerts', '[\"json\"]')) AS a FROM result)"
)


def board_data_sql(env: PackageEnv) -> Any:
    """data_sql as the collector program calls it, as the board agent."""

    async def data_sql(**arguments: Any) -> Any:
        response = await controller_sql(
            arguments, actor=agent(), factory=env.factory, store=env.store, call_id=uuid4().hex
        )
        value = json.loads(response.output)
        if response.is_error:
            raise journal_skill_support.tool_error(value["code"], value.get("message", ""))
        return journal_skill_support.tool_value(value)

    return data_sql


def alert_config(transform: str) -> dict[str, Any]:
    cfg = config()
    cfg["sources"] = [
        {
            "id": "alerts",
            "label": "Alerts",
            "system": "alerts",
            "agent": ATLAS,
            "collect": {
                "kind": "program",
                "ref": "mcp:mcp_example:list_alerts",
                "transform": transform,
            },
            "kinds": ["alert"],
            "delta_minutes": 5,
        }
    ]
    return cfg


async def test_a_program_source_turns_a_raw_tool_result_into_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service = await make_service(env)
        # The setup validates the transform: one SELECT, nothing else.
        for bad in ("DELETE FROM w.items", "SELECT 1; DELETE FROM w.items"):
            with pytest.raises(PackageError):
                await plan(service, PROJECT, alert_config(bad))
        _, resources = await set_up(env, cfg=alert_config(TRANSFORM))
        ledger = resources["ledger"]
        planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        sweep_id = planned["sweep_id"]
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=sweep_id,
            mode="full",
            sources=planned["sources"],
            key=None,
            request=None,
            run="full",
            reads="[]",
        )

        data_sql = board_data_sql(env)

        async def list_alerts(**_: Any) -> Any:
            return journal_skill_support.tool_value(ALERTS)

        monkeypatch.setattr(journal_skill_support, "SKILL_DIR", ASSETS)
        run = await journal_skill_support.run_program(
            "collect.py",
            {
                "ledger": ledger,
                "sweep_id": sweep_id,
                "mode": "full",
                "key": None,
                "programs": planned["programs"],
                "feeds": "[]",
            },
            {"data_sql": data_sql, "mcp:mcp_example:list_alerts": list_alerts},
        )
        assert run.emitted == {"sources": [{"source": "alerts", "rows": 2}]}
        merged = (await sql(env, agent(), ledger, MERGE, sweep=sweep_id))["rows"][0]
        assert merged["new"] == 2
        assert {key: row[:3] for key, row in (await items(env, ledger)).items()} == {
            "alerts:1": ("needs_you", "firing_critical", "Disk full"),
            "alerts:2": ("watch", "firing_warning", "Slow replies"),
        }

        # A transform sees only the tool's result, never the ledger: that source is a gap
        # (in a new sweep: the merged one takes no more rows).
        reader = json.loads(planned["programs"])
        reader[0]["transform"] = "SELECT id AS key, kind, title, lane AS status FROM w.items"
        next_sweep = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=next_sweep,
            mode="full",
            sources=planned["sources"],
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        leak = await journal_skill_support.run_program(
            "collect.py",
            {
                "ledger": ledger,
                "sweep_id": next_sweep,
                "mode": "full",
                "key": None,
                "programs": json.dumps(reader),
                "feeds": "[]",
            },
            {"data_sql": data_sql, "mcp:mcp_example:list_alerts": list_alerts},
        )
        assert "error" in leak.emitted["sources"][0], leak.emitted


async def test_a_program_source_keeps_its_read_while_a_quick_sweep_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=alert_config(TRANSFORM))
        ledger = resources["ledger"]
        planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=planned["sweep_id"],
            mode="full",
            sources=planned["sources"],
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        clock = 0.0
        busy_until = 75.0
        reads: list[datetime] = []
        data_sql = board_data_sql(env)
        real_clock = time.monotonic

        async def sleep(seconds: float) -> None:
            nonlocal clock
            clock += seconds

        async def list_alerts(**_: Any) -> Any:
            reads.append(datetime.now(UTC))
            return journal_skill_support.tool_value(ALERTS)

        async def contended_sql(**arguments: Any) -> Any:
            nonlocal clock
            if arguments.get("commit") and clock < busy_until:
                clock += 18.0
                raise journal_skill_support.tool_error("conflict")
            return await data_sql(**arguments)

        monkeypatch.setattr("asyncio.sleep", sleep)
        monkeypatch.setattr("time.monotonic", lambda: real_clock() + clock)
        monkeypatch.setattr(journal_skill_support, "SKILL_DIR", ASSETS)
        inputs = {
            "ledger": ledger,
            "sweep_id": planned["sweep_id"],
            "mode": "full",
            "key": None,
            "programs": planned["programs"],
            "feeds": "[]",
        }
        tools = {"data_sql": contended_sql, "mcp:mcp_example:list_alerts": list_alerts}
        run = await journal_skill_support.run_program("collect.py", inputs, tools)
        assert run.emitted == {"sources": [{"source": "alerts", "rows": 2}]}
        assert len(reads) == 1
        # The rows are as old as the read, not as the save that landed.
        (seen,) = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT max(epoch_ms(last_verified_at)) AS at FROM w.stage_items",
            )
        )["rows"]
        assert seen["at"] <= reads[0].timestamp() * 1000

        # A ledger that never frees up uses only the time the step has on top of the reads.
        clock, busy_until = 0.0, float("inf")
        with pytest.raises(journal_skill_support.ToolExecutionError):
            await journal_skill_support.run_program("collect.py", inputs, tools)
        collector = next(s for s in SWEEP["steps"] if s["name"] == "collect")
        assert clock <= collector["program"]["limits"]["wall_seconds"] - 240


# A tool whose input schema refuses properties it does not declare, as a strict MCP server's does.
STRICT_TOOL = "mcp:mcp_example:list_alerts"
STRICT_SCHEMA = {
    "type": "object",
    "properties": {
        "mode": {"type": "string"},
        "since": {"type": "string"},
        "active": {"type": "boolean"},
    },
    "required": ["active"],
    "additionalProperties": False,
}


async def test_a_program_source_passes_only_what_its_tool_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = alert_config(TRANSFORM)
        cfg["sources"][0]["collect"]["args"] = {"active": True}
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=planned["sweep_id"],
            mode="full",
            sources=planned["sources"],
            key=None,
            request=None,
            run="full",
            reads="[]",
        )

        async def list_alerts(**arguments: Any) -> Any:
            problems = [
                e.message for e in Draft202012Validator(STRICT_SCHEMA).iter_errors(arguments)
            ]
            if problems:
                raise journal_skill_support.tool_error("invalid_arguments", "; ".join(problems))
            return journal_skill_support.tool_value(ALERTS)

        catalog = [
            {
                "tool_id": STRICT_TOOL,
                "name": "list_alerts",
                "alias": "list_alerts",
                "input_schema": STRICT_SCHEMA,
            }
        ]

        monkeypatch.setattr(journal_skill_support, "SKILL_DIR", ASSETS)

        async def collect(programs: str, sweep_id: str = planned["sweep_id"]) -> Any:
            return await journal_skill_support.run_program(
                "collect.py",
                {
                    "ledger": ledger,
                    "sweep_id": sweep_id,
                    "mode": "full",
                    "key": None,
                    "programs": programs,
                    "feeds": "[]",
                },
                {"data_sql": board_data_sql(env), STRICT_TOOL: list_alerts},
                catalog,
            )

        # A full read never asks only for changes since the last read, even when the
        # plan knows when that was: the merge closes what a full read does not return.
        programs = json.loads(planned["programs"])
        programs[0]["since"] = "2026-01-05 08:00:00+00"
        run = await collect(json.dumps(programs))
        assert run.emitted == {"sources": [{"source": "alerts", "rows": 2}]}
        assert [c for c in run.calls if c[0] == STRICT_TOOL] == [
            (STRICT_TOOL, {"mode": "full", "active": True})
        ]
        merged = (await sql(env, agent(), ledger, MERGE, sweep=planned["sweep_id"]))["rows"][0]
        assert (merged["new"], json.loads(merged["gaps"])) == (2, [])

        # Without the fixed argument the tool refuses the call: that source is a gap
        # (in a new sweep: the merged one takes no more rows).
        bare = json.loads(planned["programs"])
        bare[0]["args"] = None
        next_sweep = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=next_sweep,
            mode="full",
            sources=planned["sources"],
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        refused = await collect(json.dumps(bare), next_sweep)
        assert "error" in refused.emitted["sources"][0], refused.emitted


async def test_a_skill_collector_is_told_the_vocabulary_and_its_evidence(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        definition = "the person forwarded it to a colleague; evidence: the forward"
        cfg = config(
            lanes=[
                {
                    "kind": "ask",
                    "status": "forwarded",
                    "lane": "waiting",
                    "definition": definition,
                }
            ]
        )
        _, resources = await set_up(env, cfg=cfg)
        workflow = await WorkflowRegistry(env.factory).get(
            resources["sweep"], owner_email=OWNER, project_id=PROJECT
        )
        assert workflow is not None
        planned = (await sql(env, agent(), resources["ledger"], PLAN, mode="full"))["rows"][0]
        renderer = WorkflowRenderer()
        steps = {step.name: step for step in workflow.steps}
        outputs = {
            name: renderer.render_text(template, {"result": {"value": {"rows": [planned]}}})
            for name, template in steps["plan"].tool_call.outputs.items()
        }
        prompt = renderer.render_text(
            steps["skills"].prompt,
            {"vars": {"ledger": resources["ledger"]}, "steps": {"plan": {"outputs": outputs}}},
        )
        # The skill source reads asks: their vocabulary, the setup's status with its
        # definition, the default statuses with theirs, and unknown for missing evidence.
        assert f"ask/forwarded -> waiting: {definition}" in prompt
        assert "ask/unanswered -> needs_you (asked_me): someone asked the person" in prompt
        assert "ask/unknown -> watch: " in prompt
        assert "use the status `unknown`" in prompt
        # Kinds the skill source does not read are left out.
        assert "pr/draft" not in prompt


PEOPLE_STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, owner, "
    "waiting_on, last_verified_at, updated_at, evidence_line) VALUES ($sweep, 'tracker', $key, "
    "'tracker', $kind, 'https://example.org/' || $key, $title, $status, $owner, $waiting_on, "
    "now(), now(), 'seen in a test')"
)


async def test_a_collector_reads_checks_first_and_who_waits_on_whom(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = config(owners=["dev-alice"])
        cfg["sources"][0]["collect"] = {"kind": "skill", "ref": "example-tracker-skill"}
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        workflow = await WorkflowRegistry(env.factory).get(
            resources["sweep"], owner_email=OWNER, project_id=PROJECT
        )
        assert workflow is not None
        planned = (await sql(env, agent(), ledger, PLAN, mode="full"))["rows"][0]
        renderer = WorkflowRenderer()
        steps = {step.name: step for step in workflow.steps}
        outputs = {
            name: renderer.render_text(template, {"result": {"value": {"rows": [planned]}}})
            for name, template in steps["plan"].tool_call.outputs.items()
        }
        prompt = renderer.render_text(
            steps["skills"].prompt,
            {"vars": {"ledger": ledger}, "steps": {"plan": {"outputs": outputs}}},
        )
        # A change's required checks are read before its review state, and the collector
        # learns that before any of the kind's statuses.
        lines = prompt.splitlines()
        how = next(i for i, line in enumerate(lines) if line.startswith("pr: "))
        assert "read the required check runs first and the review state second" in lines[how]
        assert how < min(i for i, line in enumerate(lines) if line.startswith("pr/"))
        assert any(line.startswith("review_request: ") for line in lines)
        assert "review_request/rereview -> needs_you (requested_of_me): " in prompt

        sweep_id = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=sweep_id,
            mode="full",
            sources=json.dumps(["tracker"]),
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        rows = [
            # The person's own change fails its checks while it waits on a reviewer.
            ("tracker:pr#1", "pr", "failing_unreviewed", "dev-alice", "dev-bob"),
            # Someone else's change the person reviewed and must look at again.
            ("tracker:pr#2", "review_request", "rereview", "dev-bob", "dev-alice"),
            # The person asked for changes; the author has not answered.
            ("tracker:pr#3", "review_request", "reviewed_waiting_author", "dev-carol", "dev-carol"),
            # A request nobody followed up for months.
            ("tracker:pr#4", "review_request", "stale_request", "dev-dan", "dev-alice"),
        ]
        for key, kind, status, owner, waiting_on in rows:
            await sql(
                env,
                agent(),
                ledger,
                PEOPLE_STAGE,
                sweep=sweep_id,
                key=key,
                kind=kind,
                title=f"Change {key[-1]}",
                status=status,
                owner=owner,
                waiting_on=waiting_on,
            )
        # A request of the person written as theirs, or the person's change written as
        # someone else's waiting on them, is refused with how to fix it.
        swapped = [
            (
                "tracker:pr#5",
                "review_request",
                "requested",
                "dev-alice",
                "dev-bob",
                "the owner is whoever asked",
            ),
            (
                "tracker:pr#6",
                "pr",
                "changes_requested",
                "dev-bob",
                "dev-alice",
                "the person is the owner",
            ),
        ]
        for key, kind, status, owner, waiting_on, hint in swapped:
            with pytest.raises(AssertionError) as refused:
                await sql(
                    env,
                    agent(),
                    ledger,
                    PEOPLE_STAGE,
                    sweep=sweep_id,
                    key=key,
                    kind=kind,
                    title="Swapped",
                    status=status,
                    owner=owner,
                    waiting_on=waiting_on,
                )
            assert "staged_owner_swapped" in str(refused.value)
            assert f"staged item {key}: owner and waiting_on are swapped" in str(refused.value)
            assert hint in str(refused.value)
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_status (sweep_id, source, ok, error) VALUES ($sweep, 'tracker', true, NULL)",
            sweep=sweep_id,
        )
        await sql(env, agent(), ledger, MERGE, sweep=sweep_id)
        focus = await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "SELECT id, lane, bucket FROM w.board_focus ORDER BY id",
        )
        assert [(r["id"], r["lane"], r["bucket"]) for r in focus["rows"]] == [
            ("tracker:pr#1", "needs_you", "triage"),
            ("tracker:pr#2", "needs_you", "triage"),
            ("tracker:pr#3", "waiting", "waiting"),
            ("tracker:pr#4", "watch", "cleanup"),
        ]


async def test_a_program_source_may_read_a_whole_teams_changes(tmp_path: Path) -> None:
    """A fixed transform cannot fix a row, so its teammates' changes are never refused."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=config(owners=["dev-alice"]))
        ledger = resources["ledger"]
        sweep_id = "sw_" + uuid4().hex
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep=sweep_id,
            mode="full",
            sources=json.dumps(["tracker"]),
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        await sql(
            env,
            agent(),
            ledger,
            PEOPLE_STAGE,
            sweep=sweep_id,
            key="tracker:team#1",
            kind="pr",
            title="A teammate's change",
            status="waiting_review",
            owner="dev-bob",
            waiting_on="dev-alice",
        )
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.stage_status (sweep_id, source, ok, error) VALUES ($sweep, 'tracker', true, NULL)",
            sweep=sweep_id,
        )
        merged = (await sql(env, agent(), ledger, MERGE, sweep=sweep_id))["rows"][0]
        assert merged["new"] == 1


async def test_a_note_can_be_about_the_whole_board(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env)
        ledger = resources["ledger"]
        note = BOARD_ACTIONS["note"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
        await sql(env, owner_actor(OWNER), ledger, note, key="", text="The release is missing")
        logged = await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "SELECT key, kind, text FROM w.log WHERE kind = 'note'",
        )
        assert logged["rows"] == [{"key": None, "kind": "note", "text": "The release is missing"}]


WORK_BOARD_0_1_0 = Path(__file__).parents[1] / "fixtures/work_board_0_1_0"


def config_0_1(**changes: Any) -> dict[str, Any]:
    """The test setup as a 0.1 release takes it: it had no presets."""
    cfg = config(**changes)
    del cfg["presets"]
    return cfg


async def test_a_board_set_up_on_0_1_0_updates_in_place_and_keeps_its_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release production runs: its ledger, items and person actions survive the update."""
    root = tmp_path / "system_skills"
    shutil.copytree(WORK_BOARD_0_1_0, root / "work-board")
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()
    try:
        assert bundled_packages()[BOARD].manifest.version == "0.1.0"
        old_sweep = json.loads((WORK_BOARD_0_1_0 / "sweep.json").read_text())
        old_open = next(s for s in old_sweep["steps"] if s["name"] == "open")["tool_call"]
        old_merge = json.loads((WORK_BOARD_0_1_0 / "merge.json").read_text())
        async with package_env(tmp_path) as env:
            await seed_project(env)
            configuration_id, resources = await set_up(env, cfg=config_0_1())
            ledger = resources["ledger"]

            # A sweep and a person's done under 0.1.0.
            sweep_id = "sw_" + uuid4().hex
            await sql(
                env,
                agent(),
                ledger,
                old_open["args"]["sql"],
                sweep=sweep_id,
                mode="full",
                sources=json.dumps(["tracker"]),
                key=None,
                request=None,
                run="full",
            )
            rows = [
                ("tracker:a#1", "pr", "changes_requested", "Fix the export"),
                ("tracker:a#2", "pr", "waiting_review", "Move tokens"),
            ]
            for key, kind, status, title in rows:
                await sql(
                    env,
                    agent(),
                    ledger,
                    STAGE,
                    sweep=sweep_id,
                    source="tracker",
                    key=key,
                    kind=kind,
                    status=status,
                    title=title,
                    verified=None,
                )
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.stage_status VALUES ($sweep, 'tracker', true, NULL)",
                sweep=sweep_id,
            )
            assert (await sql(env, agent(), ledger, old_merge, sweep=sweep_id))["rows"][0][
                "new"
            ] == 2
            # A seed written with a fingerprint of its own (as the first real setup's was),
            # then dropped as done by the person.
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.items (key, system, kind, url, title, lane, status, first_seen_at, "
                "last_seen_at, last_verified_at, fingerprint, sweep_id, source, swept_at, "
                "sweep_check) VALUES ('tracker:a#3', 'tracker', 'pr', "
                "'https://example.org/tracker:a#3', 'Seeded', 'waiting', 'waiting_review', now(), "
                "now(), now() - INTERVAL 1 HOUR, md5('guessed'), $sweep, 'tracker', now(), "
                "md5('||||'))",
                sweep=sweep_id,
            )
            rows.append(("tracker:a#3", "pr", "waiting_review", "Seeded"))
            old_board = json.loads((WORK_BOARD_0_1_0 / "board.rich.json").read_text())
            old_done = old_board["actions"]["done"]["workflow"]["steps"][0]["tool_call"]["args"]
            for key in ("tracker:a#1", "tracker:a#3"):
                await sql(env, owner_actor(OWNER), ledger, [old_done["sql"][1]], key=key)
            before = await items(env, ledger, READ.replace("w.board_items", "w.items"))
            logged = await log_count(env, ledger)

            # The Cognis that ships the new release updates the setup in place.
            monkeypatch.undo()
            bundled_packages.cache_clear()
            async with env.factory() as db:
                await seed_bundled_packages(db)
                await db.commit()
            service = await make_service(env)
            update = await service.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {
                        "package_id": BOARD,
                        "action": "configure",
                        "configuration_id": configuration_id,
                    }
                ),
            )
            bundled = json.loads((ASSETS / "cognis-package.json").read_text())["version"]
            assert update.package_version == bundled
            ledger_ops = {op.action for op in update.operations if op.resource_key == "ledger"}
            assert ledger_ops <= {"noop", "update"}, ledger_ops
            applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
            assert applied.status == "applied", applied
            after = await resources_of(env, configuration_id)
            assert after["ledger"] == ledger

            # Items, the person's done and the log are kept.
            assert await items(env, ledger) == before
            assert await log_count(env, ledger) >= logged
            # The update wrote new settings after the ledger's steps stored the focus: the
            # sweep's next precheck sees that and refreshes it.
            (planned,) = (await sql(env, agent(), ledger, PLAN, mode="delta"))["rows"]
            assert planned["refresh"] is True
            await sql(env, agent(), ledger, REFRESH)
            # The Board and Updates pages read the upgraded ledger: the open change sits in
            # its stage column, what the person did is done, and the person's moves and seen
            # mark have their tables.
            board = await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT key, board_column FROM w.kanban ORDER BY key",
            )
            assert board["rows"] == [
                {"key": "tracker:a#1", "board_column": "done"},
                {"key": "tracker:a#2", "board_column": "in_review"},
                {"key": "tracker:a#3", "board_column": "done"},
            ]
            for table in ("board_moves", "marks", "updates"):
                await sql(env, owner_actor(OWNER), ledger, f"SELECT count(*) AS n FROM w.{table}")
            # The first sweep under the new fingerprint formula reports nothing changed and
            # keeps the done item hidden.
            again = await sweep(
                env,
                ledger,
                [("tracker", key, kind, status, title) for key, kind, status, title in rows],
                ["tracker"],
                ("tracker",),
            )
            assert (again["new"], again["changed"], again["retired"]) == (0, 0, 0)
            assert await items(env, ledger) == before
            hidden = (
                "SELECT count(*) AS n FROM w.items WHERE id IN ('tracker:a#1', 'tracker:a#3') "
                "AND fingerprint IS NOT DISTINCT FROM person_fingerprint"
            )
            assert (await sql(env, owner_actor(OWNER), ledger, hidden))["rows"][0]["n"] == 2
    finally:
        monkeypatch.undo()
        bundled_packages.cache_clear()


WORK_BOARD_0_1_1 = Path(__file__).parents[1] / "fixtures/work_board_0_1_1"
# What a 0.1.1 board reads and writes: items keyed by their source key.
READ_0_1_1 = "SELECT key, lane, status, title, person_state FROM w.items ORDER BY key"
DONE_0_1_1 = json.loads((WORK_BOARD_0_1_1 / "board.rich.json").read_text())["actions"]["done"][
    "workflow"
]["steps"][0]["tool_call"]["args"]["sql"][1]


async def test_a_board_set_up_on_0_1_1_updates_in_place_and_keeps_its_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release real setups run: ledger, person actions and settings survive the update."""
    root = tmp_path / "system_skills"
    shutil.copytree(WORK_BOARD_0_1_1, root / "work-board")
    monkeypatch.setattr(package_manifest, "BUNDLED_ROOT", root)
    bundled_packages.cache_clear()
    try:
        assert bundled_packages()[BOARD].manifest.version == "0.1.1"
        async with package_env(tmp_path) as env:
            await seed_project(env)
            configuration_id, resources = await set_up(env, cfg=config_0_1(owners=["dev-alice"]))
            ledger = resources["ledger"]
            mine = {"owner": "dev-alice", "status": "waiting_review"}
            rows = [
                {"key": "tracker:a#1", "status": "changes_requested", "title": "Fix the export"},
                # The person's own PR waiting for someone else's review: 0.1.1 says needs_you.
                {"key": "tracker:a#2", "title": "Move tokens", "waiting_on": "dev-bob", **mine},
                {"key": "tracker:a#3", "title": "Own, nobody named", **mine},
            ]
            first = await json_sweep(env, ledger, rows, release=WORK_BOARD_0_1_1)
            assert first["new"] == 3
            await sql(env, owner_actor(OWNER), ledger, [DONE_0_1_1], key="tracker:a#1")
            before = await items(env, ledger, READ_0_1_1)
            assert before["tracker:a#2"][0] == "needs_you"
            logged = await log_count(env, ledger)

            # The Cognis that ships the new release updates the setup in place.
            monkeypatch.undo()
            bundled_packages.cache_clear()
            async with env.factory() as db:
                await seed_bundled_packages(db)
                await db.commit()
            service = await make_service(env)
            update = await service.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {
                        "package_id": BOARD,
                        "action": "configure",
                        "configuration_id": configuration_id,
                    }
                ),
            )
            bundled = json.loads((ASSETS / "cognis-package.json").read_text())["version"]
            assert update.package_version == bundled
            ledger_ops = {op.action for op in update.operations if op.resource_key == "ledger"}
            assert ledger_ops <= {"noop", "update"}, ledger_ops
            applied = await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
            assert applied.status == "applied", applied
            assert (await resources_of(env, configuration_id))["ledger"] == ledger

            # Items, the person's done, the log and the setup's owners are kept, and
            # the board reads the updated ledger before any sweep runs.
            assert await items(env, ledger) == before
            # Not judged by a curation yet, so it waits in triage below Next up.
            assert (await board_rows(env, ledger, "rest"))["tracker:a#2"]["stale"] is False
            assert await log_count(env, ledger) >= logged
            meta = await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT key, value FROM w.meta WHERE key IN ('owners', 'owner_statuses')",
            )
            assert {r["key"]: json.loads(r["value"]) for r in meta["rows"]} == {
                "owners": ["dev-alice"],
                "owner_statuses": [],
            }

            # The first sweep under the new release moves the own PRs that wait on
            # someone else, or on nobody for less than two working days, to waiting,
            # and the board reads the new views.
            again = await json_sweep(env, ledger, rows)
            assert (again["new"], again["retired"]) == (0, 0)
            after = await items(env, ledger)
            assert after["tracker:a#2"][0] == "waiting"
            assert after["tracker:a#3"][0] == "waiting"
            assert after["tracker:a#1"] == before["tracker:a#1"]
            # The person's own change that waits on someone shows under Everything else.
            shown = await board_rows(env, ledger, "rest")
            assert shown["tracker:a#2"]["stale"] is False
            assert shown["tracker:a#2"]["bucket"] == "waiting"
            # Waiting has a next step too: follow up with whoever it waits on.
            assert shown["tracker:a#2"]["note"] == "follow up with dev-bob if it stays quiet"
    finally:
        monkeypatch.undo()
        bundled_packages.cache_clear()


async def test_a_source_image_the_person_picks_shows_and_rows_offer_their_kinds_verbs(
    tmp_path: Path,
) -> None:
    from io import BytesIO

    from PIL import Image

    from cognis.core.artifact_revisions import write_artifact_document
    from cognis.store.deliverable_storage import hydrate_deliverable_payload
    from cognis.store.queries import get_deliverable_lineage_head

    async with package_env(tmp_path) as env:
        await seed_project(env)
        picture = BytesIO()
        Image.new("RGB", (32, 32), (20, 20, 20)).save(picture, format="PNG")
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, None, None, None, human=True),
            content=picture.getvalue(),
            filename="tracker.png",
            mime_type="image/png",
            kind="image",
            purpose="user_artifact",
        )
        cfg = config()
        cfg["sources"][0]["image"] = record.artifact_id
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        await sweep(
            env,
            ledger,
            [
                ("tracker", "tracker:a#1", "review_request", "requested", "Rewrite the store"),
                ("mail", "inbox:m1", "ask", "unanswered", "Can you approve the notes?"),
            ],
            ["tracker", "mail"],
        )

        # The board shows the picked picture wherever a row names its source; nothing
        # loads from the web.
        async with env.factory() as db:
            head = await get_deliverable_lineage_head(db, resources["board"])
        await hydrate_deliverable_payload(head, env.store)
        columns = [
            column
            for block in board_blocks(head.rich_payload)
            for column in block.get("columns", [])
            if column.get("key") == "source_icon"
        ]
        assert columns and all(len(column["images"]) == 1 for column in columns)
        (shown,) = head.rich_payload["media_manifest"].values()
        assert shown["artifact_ref"] == record.artifact_id

        # Each row offers its kind's verbs from the preset.
        asks = await board_rows(env, ledger, "requests")
        review, ask = asks["tracker:a#1"], asks["inbox:m1"]
        assert review["source_icon"] == record.artifact_id
        assert ask["source_icon"] == ""
        verbs = [key[2:] for key in review if key.startswith("v_")]
        assert [verb for verb in verbs if review[f"v_{verb}"]] == ["review", "explain"]
        assert [verb for verb in verbs if ask[f"v_{verb}"]] == ["reply", "track", "explain"]
