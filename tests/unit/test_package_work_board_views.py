"""Work board Board (Kanban) and Updates pages: columns, moves, stories and the seen mark."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from cognis.core.data_sql import controller_sql
from cognis.core.packages.live import owner_actor
from tests.unit.package_env import OWNER, PackageEnv, package_env
from tests.unit.test_package_work_board import ASSETS, OPEN, agent, config, refreshing, set_up, sql
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

STAGE = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, url, title, status, owner, waiting_on, "
    "last_verified_at, evidence_line, attrs, due_at, updated_at, last_activity_at) VALUES ($sweep, $source, $key, "
    "$system, $kind, 'https://example.org/' || $key, $title, $status, $owner, $waiting_on, now(), 'seen in a test', "
    "CAST($attrs AS JSON), now() + INTERVAL (CAST($due AS INTEGER)) DAY, now() - INTERVAL (CAST($idle AS INTEGER)) DAY, now() - INTERVAL (CAST($idle AS INTEGER)) DAY)"
)
ME = "me@example.org"


def template() -> dict[str, Any]:
    """The board document with its English labels."""
    labels = json.loads((ASSETS / "locales/en.json").read_text())
    raw = re.sub(
        r"\$\{[qt]:([a-z_]+)\}",
        lambda m: json.dumps(labels[m[1]].replace("'", "''"))[1:-1],
        (ASSETS / "board.rich.json").read_text(),
    )
    return json.loads(raw.replace("${timezone}", "UTC"))


def block(block_id: str) -> dict[str, Any]:
    pending = [b for page in template()["pages"] for b in page["blocks"]]
    while pending:
        found = pending.pop(0)
        if found.get("id") == block_id:
            return found
        pending.extend(found.get("blocks") or [])
    raise KeyError(block_id)


async def rows(env: PackageEnv, ledger: str, block_id: str, **params: Any) -> list[dict[str, Any]]:
    response = await controller_sql(
        {"sources": {"ledger": ledger}, "sql": block(block_id)["rows"]["query"], "params": params},
        actor=owner_actor(OWNER),
        factory=env.factory,
        store=env.store,
        call_id=uuid4().hex,
    )
    data = json.loads(response.output)
    assert not response.is_error, data
    return data["rows"]


async def action(env: PackageEnv, ledger: str, name: str, actor: Any = None, **params: Any) -> Any:
    statements = template()["actions"][name]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
    return await sql(env, actor or owner_actor(OWNER), ledger, statements, **params)


async def sweep(
    env: PackageEnv, ledger: str, staged: list[dict[str, Any]], sources: list[str]
) -> None:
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
    for row in staged:
        await sql(
            env,
            agent(),
            ledger,
            STAGE,
            sweep=sweep_id,
            **{
                "system": "tracker",
                "owner": None,
                "attrs": None,
                "idle": "0",
                "due": None,
                "waiting_on": None,
                **row,
            },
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
    await sql(
        env,
        agent(),
        ledger,
        refreshing(json.loads((ASSETS / "merge.json").read_text())),
        sweep=sweep_id,
    )


def board_config() -> dict[str, Any]:
    cfg = config(owners=[ME])
    cfg["sources"][0]["kinds"] = ["pr", "review_request", "issue", "change_merged", "release"]
    return cfg


async def test_work_sits_in_its_stage_column_and_a_person_moves_it(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        await sweep(
            env,
            ledger,
            [
                {
                    "source": "tracker",
                    "key": "tracker:a#1",
                    "kind": "issue",
                    "status": "assigned_me",
                    "title": "Fix the import",
                    "owner": ME,
                    "idle": "40",
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#2",
                    "kind": "pr",
                    "status": "waiting_review",
                    "title": "Cache the config",
                    "owner": ME,
                    "idle": "20",
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#3",
                    "kind": "issue",
                    "status": "open",
                    "title": "Board says review",
                    "owner": ME,
                    "attrs": json.dumps({"board_status": "In review"}),
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#4",
                    "kind": "issue",
                    "status": "open",
                    "title": "Nobody owns this",
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#5",
                    "kind": "release",
                    "status": "published",
                    "title": "Release 2.0",
                    "owner": "carol",
                },
                # A project board's own names for its stages.
                {
                    "source": "tracker",
                    "key": "tracker:a#7",
                    "kind": "issue",
                    "status": "open",
                    "title": "Board says todo",
                    "owner": ME,
                    "attrs": json.dumps({"board_status": "Todo"}),
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#8",
                    "kind": "issue",
                    "status": "open",
                    "title": "Board says backlog",
                    "owner": ME,
                    "attrs": json.dumps({"board_status": "Backlog"}),
                },
                # Its board says it is under way, so it stays there however old it is.
                {
                    "source": "tracker",
                    "key": "tracker:a#9",
                    "kind": "pr",
                    "status": "draft",
                    "title": "Old draft",
                    "owner": ME,
                    "idle": "35",
                    "attrs": json.dumps({"board_status": "In progress"}),
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#10",
                    "kind": "pr",
                    "status": "draft",
                    "title": "Fresh draft",
                    "owner": ME,
                    "idle": "3",
                },
            ],
            ["tracker", "mail"],
        )

        mine = {r["key"]: r for r in await rows(env, ledger, "board", board_view="mine")}
        # An assignment idle past curation.cleanup_after_days (30) is old work too.
        assert {k: r["col"] for k, r in mine.items()} == {
            "tracker:a#1": "backlog",
            "tracker:a#2": "in_review",
            "tracker:a#3": "in_review",
            "tracker:a#7": "ready",
            "tracker:a#8": "backlog",
            "tracker:a#9": "in_progress",
            "tracker:a#10": "in_progress",
        }
        # Idle more than 30 days is stuck, more than 14 suspicious.
        assert (mine["tracker:a#1"]["board_badge"], mine["tracker:a#2"]["board_badge"]) == (
            "Stuck 40 d",
            "20 d idle",
        )
        unowned = await rows(env, ledger, "board", board_view="unowned")
        # Updates never sit on the board.
        assert [r["key"] for r in unowned] == ["tracker:a#4"]

        await action(env, ledger, "move_column", key="tracker:a#1", column="in_progress")
        mine = {r["key"]: r["col"] for r in await rows(env, ledger, "board", board_view="mine")}
        assert mine["tracker:a#1"] == "in_progress"
        # Only a person moves work, and only to a column of the board.
        with pytest.raises(AssertionError):
            await action(
                env, ledger, "move_column", actor=agent(), key="tracker:a#2", column="done"
            )
        with pytest.raises(AssertionError, match="Unknown column"):
            await action(env, ledger, "move_column", key="tracker:a#2", column="later")
        await action(env, ledger, "move_column", key="tracker:a#3", column="ready")

        # A move holds until the item changes in its source, its board status too; work
        # its source closed stays on the board as done.
        await sweep(
            env,
            ledger,
            [
                {
                    "source": "tracker",
                    "key": "tracker:a#1",
                    "kind": "issue",
                    "status": "closed",
                    "title": "Fix the import",
                    "owner": ME,
                },
                {
                    "source": "tracker",
                    "key": "tracker:a#3",
                    "kind": "issue",
                    "status": "open",
                    "title": "Board says review",
                    "owner": ME,
                    "attrs": json.dumps({"board_status": "In progress"}),
                },
                # Closed in its source 10 days ago and first seen now: done work leaves the
                # board 7 days after it was done in its source, not after the sweep saw it.
                {
                    "source": "tracker",
                    "key": "tracker:a#6",
                    "kind": "issue",
                    "status": "closed",
                    "title": "Closed long ago",
                    "owner": ME,
                    "idle": "10",
                },
            ],
            ["tracker"],
        )
        everything = {
            r["key"]: r["col"] for r in await rows(env, ledger, "board", board_view="all")
        }
        assert (everything["tracker:a#1"], everything["tracker:a#3"]) == ("done", "in_progress")
        assert "tracker:a#6" not in everything


async def test_old_work_leaves_the_active_columns_in_every_lane(tmp_path: Path) -> None:
    def row(n: int, kind: str, status: str, idle: int, **extra: Any) -> dict[str, Any]:
        return {
            "source": "tracker",
            "key": f"tracker:a#{n}",
            "kind": kind,
            "status": status,
            "title": f"Item {n}",
            "owner": ME,
            "idle": str(idle),
            **extra,
        }

    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        await sweep(
            env,
            ledger,
            [
                row(1, "issue", "in_progress", 164, waiting_on="dana"),  # waiting lane
                row(2, "pr", "waiting_review", 60, waiting_on="dana"),  # waiting lane
                row(3, "pr", "draft", 35),  # watch lane
                row(4, "pr", "approved_pending", 90),  # watch lane
                row(5, "pr", "changes_requested", 45),  # needs the person
                row(6, "pr", "waiting_review", 29, waiting_on="dana"),  # not old yet
                row(7, "pr", "waiting_review", 60, waiting_on="dana", due="1"),  # due soon
                row(8, "pr", "waiting_review", 60, waiting_on="dana", due="20"),
                row(
                    9, "pr", "waiting_review", 60, waiting_on="dana"
                ),  # the person sets its priority
                row(10, "issue", "open", 60, attrs=json.dumps({"board_status": "In progress"})),
                row(11, "issue", "in_progress", 60, waiting_on="dana"),  # the person moves it
                row(12, "issue", "in_progress", 60, waiting_on="dana"),  # the person snoozes it
                # Its source has a stage this board does not.
                row(
                    13,
                    "issue",
                    "in_progress",
                    60,
                    waiting_on="dana",
                    attrs=json.dumps({"board_status": "Blocked"}),
                ),
            ],
            ["tracker"],
        )
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            refreshing(
                [
                    "INSERT INTO w.prefs (item_id, priority, set_at) VALUES ('tracker:a#9', 'high', now())",
                    "UPDATE w.items SET snoozed_until = now() + INTERVAL 5 DAY WHERE id = 'tracker:a#12'",
                ]
            ),
        )
        await action(env, ledger, "move_column", key="tracker:a#11", column="in_review")

        cards = {r["key"]: r for r in await rows(env, ledger, "board", board_view="all")}
        assert {int(k.split("#")[1]): r["col"] for k, r in cards.items()} == {
            1: "backlog",
            2: "backlog",
            3: "backlog",
            4: "backlog",
            5: "backlog",
            6: "in_review",
            7: "in_review",
            8: "backlog",
            9: "in_review",
            10: "in_progress",
            11: "in_review",
            12: "backlog",
            13: "backlog",
        }
        # Done after a move finishes the item, a move out of Done reopens it, and a snooze
        # in between (it stamps the same time) changes neither.
        for name, extra, expected in (
            ("done", {}, "done"),
            ("move_column", {"column": "ready"}, "ready"),
            ("snooze", {"until": "2099-01-01T09:00", "remind": ""}, "ready"),
            ("done", {}, "done"),
        ):
            await action(env, ledger, name, key="tracker:a#11", **extra)
            shown = await rows(env, ledger, "board", board_view="all")
            assert {r["key"]: r["col"] for r in shown}["tracker:a#11"] == expected
        # A card says how long it was idle once: in its badge.
        assert cards["tracker:a#2"]["board_badge"] == "Stuck 60 d"
        assert "idle" not in cards["tracker:a#2"]["source_label"]


async def test_updates_are_stories_never_work_and_can_be_marked_seen(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        staged = [
            {
                "source": "tracker",
                "key": f"tracker:m{i}",
                "kind": "change_merged",
                "status": "published",
                "title": f"Change {i}",
                "owner": "bob",
                "attrs": json.dumps({"group": "web"}),
            }
            for i in range(3)
        ] + [
            {
                "source": "tracker",
                "key": "tracker:r1",
                "kind": "release",
                "status": "published",
                "title": "Release 2.0",
                "owner": "carol",
            },
        ]
        await sweep(env, ledger, staged, ["tracker", "mail"])
        # The curation merges the day's changes of one repository into one story.
        await sql(
            env,
            agent(),
            ledger,
            [
                "INSERT INTO w.curation (item_id, verdict, priority, merge_into, fingerprint, sweep_id, curated_at) "
                "SELECT id, 'watch', 'normal', 'tracker:m0', fingerprint, 'sw_test', now() FROM w.items "
                "WHERE id LIKE 'tracker:m%'",
                # It judges the release important: a large story.
                "INSERT INTO w.curation (item_id, verdict, priority, fingerprint, sweep_id, curated_at) "
                "SELECT id, 'watch', 'high', fingerprint, 'sw_test', now() FROM w.items WHERE id = 'tracker:r1'",
            ],
        )

        stories = {r["key"]: r for r in await rows(env, ledger, "stories")}
        people = {r["key"]: r for r in await rows(env, ledger, "people")}
        assert set(stories) == {"tracker:r1"} and stories["tracker:r1"]["size"] == "large"
        assert set(people) == {"tracker:m0"}
        assert (
            people["tracker:m0"]["title"] == "3 changes merged · web: Change 0, Change 1, Change 2"
        )
        assert people["tracker:m0"]["consequence"] == "Change 0 · Change 1 · Change 2"
        # Updates are never Today's work.
        focus = await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "SELECT DISTINCT bucket FROM w.board_focus "
            "WHERE key LIKE 'tracker:m%' OR key = 'tracker:r1'",
        )
        assert focus["rows"] == [{"bucket": "update"}]

        assert all(r["unseen"] for r in [*stories.values(), *people.values()])
        await action(env, ledger, "mark_seen")
        stories = await rows(env, ledger, "stories")
        assert [r["unseen"] for r in stories] == [False]
        # Only a person marks updates as seen.
        with pytest.raises(AssertionError):
            await action(env, ledger, "mark_seen", actor=agent())

        # A new change folded into a story already seen makes the story new again.
        new = {**staged[0], "key": "tracker:m9", "title": "Change 9"}
        await sweep(env, ledger, [*staged, new], ["tracker", "mail"])
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.curation (item_id, verdict, priority, merge_into, fingerprint, sweep_id, curated_at) "
            "SELECT id, 'watch', 'normal', 'tracker:m0', fingerprint, 'sw_test', now() FROM w.items "
            "WHERE id = 'tracker:m9'",
        )
        people = {r["key"]: r for r in await rows(env, ledger, "people")}
        assert people["tracker:m0"]["unseen"] is True
        assert people["tracker:m0"]["title"].startswith("4 changes merged · web: ")
