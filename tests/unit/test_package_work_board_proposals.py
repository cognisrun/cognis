"""Work board 0.2: linking, proposals and their authorization (docs/specs/work-board-v2.md §1–§4)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest

from cognis.core.packages.live import owner_actor
from cognis.core.rich_data import RichDataService
from cognis.core.work_actions import WORK_ACTION_TARGET_TYPES
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_package_work_board import MERGE, OPEN, agent, config, set_up, sql
from tests.unit.test_package_work_board_actions import new_ledger
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

ASSETS = Path(__file__).parents[2] / "cognis/system_skills/work-board"
MANIFEST = json.loads((ASSETS / "cognis-package.json").read_text())
BOARD_ACTIONS = json.loads((ASSETS / "board.rich.json").read_text())["actions"]
TARGETS = [
    {"id": "records", "type": "records", "label": "Records", "agent": ATLAS},
    {"id": "chat", "type": "chat", "label": "Chat", "agent": ATLAS},
]
AUTHORIZE = [
    {"kind": "item.create", "mode": "auto"},
    {"kind": "message.send", "mode": "auto"},
    # A rule for the kind and the target wins over the rule for the kind alone.
    {"kind": "message.send", "target": "chat", "mode": "ask"},
    {"kind": "record.create", "mode": "never"},
    {"kind": "item.plan", "target": "board", "mode": "auto"},
]
STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, "
    "last_verified_at, evidence_line, thread, closes) VALUES ($sweep, $source, $key, $system, "
    "$kind, $url, $title, $status, now(), 'seen in a test', $thread, $closes)"
)


def action(name: str) -> list[str]:
    """A board action's SQL with its document placeholders filled as the board does."""
    statements = BOARD_ACTIONS[name]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
    return [re.sub(r"\$\{q:[a-z_]+\}", "text", s) for s in statements]


def workflow_steps() -> list[tuple[str, dict[str, Any]]]:
    """Every step of every workflow the package declares, board actions included."""
    steps = [
        (f"board:{name}:{step['name']}", step)
        for name, spec in BOARD_ACTIONS.items()
        if "workflow" in spec  # the others open a chat
        for step in spec["workflow"]["steps"]
    ]
    for path in sorted(ASSETS.glob("*.json")):
        spec = json.loads(path.read_text())
        if isinstance(spec, dict) and "workflow_id" in spec:
            steps += [(f"{path.name}:{step['name']}", step) for step in spec["steps"]]
    return steps


def test_every_deterministic_ledger_step_declares_its_side_effects() -> None:
    data_steps = [
        (name, step["tool_call"])
        for name, step in workflow_steps()
        if step.get("type") == "tool_call" and step["tool_call"]["tool"] == "data_sql"
    ]
    assert len(data_steps) > 20
    assert [name for name, call in data_steps if call.get("allow_side_effects") is not True] == []


def test_the_action_policy_knows_every_registered_kind_and_its_targets() -> None:
    db = duckdb.connect()
    db.execute("ATTACH ':memory:' AS w")
    db.execute("USE w")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute(
        "INSERT INTO meta VALUES ('targets', ?)",
        [
            json.dumps(
                [{"id": t, "type": t} for t in ("records", "notes", "journal", "chat", "mail")]
            )
        ],
    )
    # A source that offers a verb is the target of source.action.
    sources = [{"id": "mon", "kinds": ["note"], "actions": [{"verb": "mute", "label": "Mute"}]}]
    db.execute("INSERT INTO meta VALUES ('sources', ?)", [json.dumps(sources)])
    db.execute((ASSETS / "lanes.sql").read_text())
    db.execute((ASSETS / "policy.sql").read_text())
    fits = db.execute(
        "SELECT kind, list(type ORDER BY type) FROM action_policy "
        "WHERE coalesce(reason, '') <> 'this target does not take this action' GROUP BY kind"
    ).fetchall()
    assert {kind: tuple(types) for kind, types in fits} == {
        kind: tuple(sorted(types)) for kind, types in WORK_ACTION_TARGET_TYPES.items()
    }
    authorize = MANIFEST["config_schema"]["properties"]["authorize"]["items"]["properties"]
    assert set(authorize["kind"]["enum"]) == set(WORK_ACTION_TARGET_TYPES)


def test_a_new_ledger_runs_every_maintain_step_twice(tmp_path: Path) -> None:
    # Maintain steps run again whenever their digest changes, also on a v3 ledger.
    from tests.unit.test_package_work_board_actions import maintain

    with new_ledger(tmp_path / "w.duckdb") as db:
        maintain(db)
        assert db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchall() == [
            ("4",)
        ]


def test_a_source_action_runs_only_a_verb_its_source_offers_on_its_own_objects(
    tmp_path: Path,
) -> None:
    sources = [
        {"id": "mon", "agent": "agent-a", "kinds": ["alert"], "actions": [{"verb": "acknowledge"}]},
        {"id": "trk", "agent": "agent-a", "kinds": ["issue"]},
    ]
    with new_ledger(tmp_path / "w.duckdb") as db:
        db.execute(
            "INSERT INTO meta VALUES ('agent', 'agent-a'), ('sources', ?), ('authorize', ?)",
            [
                json.dumps(sources),
                json.dumps([{"kind": "source.action", "target": "source:mon", "mode": "ask"}]),
            ],
        )
        db.execute(
            "INSERT INTO links (item_id, system, kind, key, title, state, role, first_seen_at, "
            "last_seen_at, source, fingerprint) VALUES "
            "('mon:1', 'mon', 'alert', 'mon:1', 'Disk full', 'firing', 'origin', now(), now(), 'mon', ''), "
            "('trk:1', 'trk', 'issue', 'trk:1', 'Bug', 'open', 'origin', now(), now(), 'trk', '')"
        )

        def problems(target: str, verb: str, keys: list[str]) -> list[str]:
            db.execute("BEGIN")
            db.execute(
                "INSERT INTO proposals (id, origin, created_at, state) "
                "VALUES ('p1', 'sweep', now(), 'open')"
            )
            db.execute(
                'INSERT INTO proposal_actions (proposal_id, n, "group", kind, target, title, params, '
                "mode, selected) VALUES ('p1', 1, 'Ops', 'source.action', ?, 'Act', ?, 'ask', false)",
                [target, json.dumps({"verb": verb, "keys": keys})],
            )
            rows = db.execute("SELECT problem FROM cognis_guard").fetchall()
            db.execute("ROLLBACK")
            return [row[0] for row in rows if "does not offer" in row[0]]

        assert problems("source:mon", "acknowledge", ["mon:1"]) == []
        assert problems("source:mon", "silence", ["mon:1"]) == [
            "proposal p1 action 1: source mon does not offer silence on these objects"
        ]
        # Not an object of that source, or none at all.
        assert len(problems("source:mon", "acknowledge", ["trk:1"])) == 1
        assert len(problems("source:mon", "acknowledge", [])) == 1
        # A source that lists no verb offers none, whatever a preset knows.
        assert len(problems("source:trk", "acknowledge", ["trk:1"])) == 1

        # An approved action no longer in the source's scope when its run claims it
        # fails instead of running.
        db.execute(
            "INSERT INTO proposals (id, origin, created_at, state) "
            "VALUES ('p2', 'sweep', now(), 'open')"
        )
        db.execute(
            'INSERT INTO proposal_actions (proposal_id, n, "group", kind, target, title, params, '
            "mode, selected, result, authorized, authorized_at) VALUES ('p2', 1, 'Ops', "
            "'source.action', 'source:mon', 'Act', ?, 'ask', true, 'pending', 'approved', now())",
            [json.dumps({"verb": "acknowledge", "keys": ["mon:1"]})],
        )
        narrowed = [{**sources[0], "actions": [{"verb": "acknowledge", "kinds": ["deploy"]}]}]
        db.execute("UPDATE meta SET value = ? WHERE key = 'sources'", [json.dumps(narrowed)])
        claim = json.loads((ASSETS / "claim.json").read_text())
        for statement in claim[1:5]:
            db.execute(statement.replace("w.", ""), {"target": "source:mon"})
        assert db.execute(
            "SELECT result, reason FROM proposal_actions WHERE proposal_id = 'p2'"
        ).fetchall() == [("failed", "not allowed by the board setup")]

        # A setup that takes the source's last verb away also takes away its act
        # schedule; the settings write fails what was still waiting for it.
        db.execute(
            'INSERT INTO proposal_actions (proposal_id, n, "group", kind, target, title, params, '
            "mode, selected, result, authorized, authorized_at) VALUES ('p2', 2, 'Ops', "
            "'source.action', 'source:mon', 'Act', ?, 'ask', true, 'pending', 'approved', now())",
            [json.dumps({"verb": "acknowledge", "keys": ["mon:1"]})],
        )
        db.execute(
            "UPDATE meta SET value = ? WHERE key = 'sources'",
            [json.dumps([{key: value for key, value in sources[0].items() if key != "actions"}])],
        )
        settings = next(r for r in MANIFEST["resources"] if r["key"] == "settings")
        for statement in settings["event_sql"]:
            db.execute(statement.replace("w.", "").replace("current_actor()", "'agent-a'"))
        assert db.execute(
            "SELECT result, reason FROM proposal_actions WHERE proposal_id = 'p2' AND n = 2"
        ).fetchall() == [("failed", "its target was removed from the board setup")]


async def stage_sweep(env, ledger: str, rows: list[dict[str, Any]], sources: list[str]) -> dict:
    sweep_id = "sw_" + uuid4().hex
    await sql(
        env,
        agent(),
        ledger,
        OPEN,
        sweep=sweep_id,
        mode="full",
        sources=json.dumps(sources),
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
            STAGE,
            sweep=sweep_id,
            **{"thread": None, "closes": None, "url": None, **row},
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
    return (await sql(env, agent(), ledger, MERGE, sweep=sweep_id))["rows"][0]


async def links_of(env, ledger: str) -> dict[str, tuple[str, str]]:
    rows = (await sql(env, agent(), ledger, "SELECT key, item_id, role FROM w.links ORDER BY key"))[
        "rows"
    ]
    return {row["key"]: (row["item_id"], row["role"]) for row in rows}


async def test_the_sweep_links_what_belongs_to_one_piece_of_work(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = config()
        cfg["sources"][1].update(system="mail")
        _, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        tracker = {"source": "tracker", "system": "tracker"}
        mail = {"source": "mail", "system": "mail", "kind": "ask", "status": "unanswered"}
        first = await stage_sweep(
            env,
            ledger,
            [
                {
                    **tracker,
                    "key": "tracker:a#1",
                    "kind": "issue",
                    "status": "assigned_me",
                    "title": "Export fails",
                    "url": "https://example.org/a/1",
                },
                # Two messages of one thread are one item.
                {**mail, "key": "mail:m1", "title": "Release date?", "thread": "t-9"},
                {**mail, "key": "mail:m2", "title": "Re: Release date?", "thread": "t-9"},
                # A chain seen at once: m3 and m4 share a page, m4 and m6 a thread.
                {**mail, "key": "mail:m3", "title": "Budget", "url": "https://example.org/b"},
                {
                    **mail,
                    "key": "mail:m4",
                    "title": "Budget, see",
                    "url": "https://example.org/b",
                    "thread": "t-4",
                },
                {**mail, "key": "mail:m6", "title": "Re: Budget", "thread": "t-4"},
            ],
            ["tracker", "mail"],
        )
        assert first["new"] == 3
        second = await stage_sweep(
            env,
            ledger,
            [
                # A change that closes the issue joins it; a message about its page too.
                {
                    **tracker,
                    "key": "tracker:a#7",
                    "kind": "pr",
                    "status": "waiting_review",
                    "title": "Fix the export",
                    "closes": "tracker:a#1",
                },
                {**mail, "key": "mail:m5", "title": "Export", "url": "https://example.org/a/1"},
            ],
            ["tracker", "mail"],
        )
        # One item changed: it gained two links.
        assert (second["new"], second["changed"]) == (0, 1)
        assert await links_of(env, ledger) == {
            "mail:m1": ("mail:m1", "origin"),
            "mail:m2": ("mail:m1", "thread"),
            "mail:m3": ("mail:m3", "origin"),
            "mail:m4": ("mail:m3", "thread"),
            "mail:m5": ("tracker:a#1", "thread"),
            "mail:m6": ("mail:m3", "thread"),
            "tracker:a#1": ("tracker:a#1", "origin"),
            "tracker:a#7": ("tracker:a#1", "record"),
        }
        # The issue now waits on its review: the most urgent of its links decides.
        lanes = await sql(env, agent(), ledger, "SELECT id, lane FROM w.items ORDER BY id")
        assert lanes["rows"] == [
            {"id": "mail:m1", "lane": "needs_you"},
            {"id": "mail:m3", "lane": "needs_you"},
            {"id": "tracker:a#1", "lane": "needs_you"},
        ]


async def test_an_input_becomes_a_proposal_whose_modes_the_setup_decides(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _, resources = await set_up(env, cfg=config(targets=TARGETS, authorize=AUTHORIZE))
        ledger = resources["ledger"]
        person = owner_actor(OWNER)
        policy = {
            (row["kind"], row["target"]): (row["mode"], row["reason"])
            for row in (
                await sql(
                    env, agent(), ledger, "SELECT kind, target, mode, reason FROM w.action_policy"
                )
            )["rows"]
        }
        assert policy[("item.create", "board")] == ("auto", None)
        assert policy[("message.send", "chat")] == ("ask", None)
        assert policy[("record.create", "records")] == ("never", "not allowed by the board setup")
        assert policy[("note.write", "records")][0] == "never"
        assert policy[("pipeline.start", "board")] == (
            "never",
            "available after the next board update",
        )
        assert policy[("item.plan", "board")] == ("auto", None)
        assert policy[("item.update", "board")] == ("ask", None)

        # The person drops plain text and a link into the board.
        with pytest.raises(AssertionError):
            await sql(env, person, ledger, action("intake"), text="", links="")
        await sql(
            env,
            person,
            ledger,
            action("intake"),
            text="Ask the team about the export, see https://example.org/a/1",
            links="",
        )
        (proposal,) = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT id, CAST(input_links AS VARCHAR) AS links FROM w.proposals",
            )
        )["rows"]
        assert json.loads(proposal["links"]) == ["https://example.org/a/1"]
        pid = proposal["id"]

        def propose(rows: str, mode: str | None = None) -> list[str]:
            chosen = (
                f"'{mode}'"
                if mode
                else ("CASE WHEN coalesce(p.mode, 'never') = 'never' THEN 'ask' ELSE p.mode END")
            )
            return [
                'INSERT INTO w.proposal_actions (proposal_id, n, "group", kind, target, title, '
                f"params, item_id, mode, selected, result, reason) SELECT $pid, v.n, 'Export', "
                f"v.kind, v.target, v.title, CAST(v.params AS JSON), NULL, {chosen}, "
                "coalesce(p.mode, 'never') <> 'never', CASE WHEN coalesce(p.mode, 'never') = "
                "'never' THEN 'failed' END, CASE WHEN coalesce(p.mode, 'never') = 'never' THEN "
                f"coalesce(p.reason, 'unknown target') END FROM (VALUES {rows}) "
                "v(n, kind, target, title, params) LEFT JOIN w.action_policy p "
                "ON p.kind = v.kind AND p.target = v.target",
                "UPDATE w.proposals SET interpreted_at = now(), summary = 'Export' WHERE id = $pid",
            ]

        send = "(2, 'message.send', 'chat', 'Ask the team', '{\"text\": \"Any news?\"}')"
        # The agent cannot choose a mode the setup does not give, nor approve.
        with pytest.raises(AssertionError, match="its mode is ask by the board setup"):
            await sql(env, agent(), ledger, propose(send, "auto"), pid=pid)
        await sql(
            env,
            agent(),
            ledger,
            propose(
                "(1, 'item.create', 'board', 'Export follow-up', "
                '\'{"title": "Export follow-up", "kind": "task"}\'), '
                f"{send}, "
                "(3, 'record.create', 'records', 'File it', '{\"title\": \"Export\"}'), "
                # Plans the item action 1 creates, applied in the same run.
                "(4, 'item.plan', 'board', 'Plan it', "
                f'\'{{"item_id": "item:{pid}:1", "plan_day": "2026-01-05"}}\')'
            ),
            pid=pid,
        )
        with pytest.raises(AssertionError, match="only a person approves"):
            await sql(
                env,
                agent(),
                ledger,
                "UPDATE w.proposal_actions SET authorized = 'approved', authorized_at = now(), "
                "result = 'pending' WHERE proposal_id = $pid AND n = 2",
                pid=pid,
            )
        # Only an auto rule lets the agent mark an action to run without asking.
        with pytest.raises(AssertionError, match="runs without asking only under an auto rule"):
            await sql(
                env,
                agent(),
                ledger,
                "UPDATE w.proposal_actions SET authorized = 'pre', authorized_at = now(), "
                "result = 'pending' WHERE proposal_id = $pid AND n = 2",
                pid=pid,
            )

        settle = json.loads((ASSETS / "settle.json").read_text())
        # The schedules pass the setup's own settings; read them as stored.
        stored = (
            await sql(
                env,
                agent(),
                ledger,
                "SELECT key, value FROM w.meta WHERE key IN ('authorize', 'targets')",
            )
        )["rows"]
        settings = {row["key"]: row["value"] for row in stored}
        settled = await sql(env, agent(), ledger, settle, id=pid, **settings)
        assert settled["rows"] == [{"actions": 4, "auto": 2}]

        # The board applies what may run; the item is the board's own.
        applied = await sql(
            env, agent(), ledger, json.loads((ASSETS / "apply.json").read_text()), **settings
        )
        assert applied["rows"] == [{"done": 2, "failed": 0}]
        actions = await sql(
            env,
            agent(),
            ledger,
            "SELECT n, mode, selected, result, authorized, item_id, reason FROM w.proposal_actions "
            "WHERE proposal_id = $pid ORDER BY n",
            pid=pid,
        )
        assert actions["rows"] == [
            {
                "n": 1,
                "mode": "auto",
                "selected": True,
                "result": "done",
                "authorized": "pre",
                "item_id": f"item:{pid}:1",
                "reason": None,
            },
            {
                "n": 2,
                "mode": "ask",
                "selected": True,
                "result": None,
                "authorized": None,
                "item_id": None,
                "reason": None,
            },
            {
                "n": 3,
                "mode": "ask",
                "selected": False,
                "result": "failed",
                "authorized": None,
                "item_id": None,
                "reason": "not allowed by the board setup",
            },
            {
                "n": 4,
                "mode": "auto",
                "selected": True,
                "result": "done",
                "authorized": "pre",
                "item_id": f"item:{pid}:1",
                "reason": None,
            },
        ]
        item = await sql(
            env,
            agent(),
            ledger,
            "SELECT title, lane, CAST(plan_day AS VARCHAR) AS plan_day FROM w.items WHERE id = $id",
            id=f"item:{pid}:1",
        )
        assert item["rows"] == [
            {"title": "Export follow-up", "lane": "needs_you", "plan_day": "2026-01-05"}
        ]
        # An item of the board's own exists only through an applied item.create.
        with pytest.raises(AssertionError, match="created without an applied item.create"):
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.items (id, title, kind, lane, first_seen_at, updated_at, "
                "fingerprint, last_seen_at, sweep_id, swept_at, sweep_check) VALUES "
                "('item:x:9', 'Made up', 'task', 'needs_you', TIMESTAMPTZ '2020-01-01 00:00:00+00', "
                "TIMESTAMPTZ '2020-01-01 00:00:00+00', md5('x'), now(), 'x', "
                "TIMESTAMPTZ '2020-01-01 00:00:00+00', md5('x'))",
            )

        # The person approves the message; it waits for its target agent.
        await sql(env, person, ledger, action("apply_proposal"), proposal_id=pid, selected="2")
        approved = await sql(
            env,
            agent(),
            ledger,
            "SELECT result, authorized FROM w.proposal_actions WHERE proposal_id = $pid AND n = 2",
            pid=pid,
        )
        assert approved["rows"] == [{"result": "pending", "authorized": "approved"}]
        # What the person approved cannot change afterwards, in any later batch.
        with pytest.raises(AssertionError, match="changed after it was authorized"):
            await sql(
                env,
                agent(),
                ledger,
                'UPDATE w.proposal_actions SET params = CAST(\'{"text": "Other"}\' AS JSON) '
                "WHERE proposal_id = $pid AND n = 2",
                pid=pid,
            )
        # A message in the person's name that no auto rule covers goes through the draft
        # gate, even once approved in the proposal.
        claimed = await sql(
            env,
            agent(),
            ledger,
            json.loads((ASSETS / "claim.json").read_text()),
            target="chat",
            **settings,
        )
        assert [(row["n"], row["draft"], row["text"]) for row in claimed["rows"]] == [
            (2, True, "Any news?")
        ]
        # Every page of the board evaluates on this ledger, proposals included.
        async with env.factory() as db:
            head = await get_deliverable_lineage_head(db, resources["board"])
        await hydrate_deliverable_payload(head, env.store)
        data = RichDataService(env.factory, env.store, env.runtime)
        shown = {}
        for page in head.rich_payload["pages"]:
            evaluated = await data.evaluate(head, {}, strict=True, page=page["id"])
            shown.update(evaluated.model_dump(mode="json")["blocks"])
        assert any(pid in json.dumps(block) for block in shown.values())
        # Settings changed outside the setup stop every apply step.
        with pytest.raises(AssertionError, match="changed outside its setup"):
            await sql(
                env,
                agent(),
                ledger,
                json.loads((ASSETS / "apply.json").read_text()),
                authorize="[]",
                targets=settings["targets"],
            )
