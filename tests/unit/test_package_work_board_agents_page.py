"""Work board: the Agents page, results still to read on Today, and saved quick filters."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cognis.core.packages.live import owner_actor
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_package_work_board import agent, set_up, sql
from tests.unit.test_package_work_board_views import (
    ME,
    action,
    board_config,
    rows,
    sweep,
    template,
)
from tests.unit.test_project_apps import seed_project

pytestmark = pytest.mark.asyncio

ISSUE = {
    "source": "tracker",
    "kind": "issue",
    "status": "assigned_me",
    "owner": ME,
}
WARNING = (
    "## Outcome\n\nThe **import** fails on empty rows.\n\nThe old key expires before Friday, 18:00."
)


async def test_finished_work_shows_whatever_became_of_its_item(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        staged = [
            {**ISSUE, "key": "tracker:open", "title": "Fix the import"},
            {**ISSUE, "key": "tracker:closing", "title": "Rotate the key"},
        ]
        await sweep(env, ledger, staged, ["tracker", "mail"])

        async def finish(work_id: str, key: str, result: str, state: str = "done") -> None:
            await action(
                env,
                ledger,
                "record_work",
                work_id=work_id,
                key=key,
                verb="investigate",
                agent="night_owl",
                state=state,
                result=result,
                ref="",
                finished_at="2100-01-01T00:00:00+00:00",
                title="",
            )
            await sql(
                env,
                agent(),
                ledger,
                "UPDATE w.runs SET finished_at = now() WHERE work_id = $work_id",
                work_id=work_id,
            )

        async def mark(name: str) -> None:
            run = next(
                r for r in await rows(env, ledger, "agent_runs") if r["work_id"] == "conv:closing"
            )
            await action(env, ledger, name, work_id="conv:closing", revision=run["revision"])

        await finish("conv:open", "tracker:open", WARNING)
        await finish("conv:closing", "tracker:closing", WARNING)
        await finish("conv:gone", "tracker:gone", "Deliverable: dlv_1 (Report)\n\nAll is well.")
        await finish("conv:cut", "tracker:gone", "x" * 2048)
        await finish("conv:failed", "tracker:gone", "Please try again", state="failed")
        await finish("conv:long", "tracker:gone", "The disk fills up slowly. " * 12)
        closed = {**staged[1], "status": "closed"}
        await sweep(env, ledger, [staged[0], closed], ["tracker", "mail"])

        runs = {r["work_id"]: r for r in await rows(env, ledger, "agent_runs")}
        assert {k: r["title"] for k, r in runs.items()} == {
            "conv:open": "Fix the import",
            "conv:closing": "Rotate the key",
            "conv:gone": "tracker:gone",
            "conv:cut": "tracker:gone",
            "conv:failed": "tracker:gone",
            "conv:long": "tracker:gone",
        }
        # A preview ends at a word and says that there is more.
        preview = runs["conv:long"]["note"]
        assert preview.endswith("…") and len(preview) <= 201
        assert runs["conv:long"]["result"].startswith(preview.removesuffix("…") + " ")
        assert runs["conv:closing"]["note"] == "The import fails on empty rows."
        assert runs["conv:closing"]["badge"] == "Investigate · Finished"
        assert runs["conv:closing"]["result"] == WARNING
        assert runs["conv:closing"]["agent"] == "Night owl"
        assert runs["conv:gone"]["result"] == "All is well."
        assert [k for k, r in runs.items() if r["cut"]] == ["conv:cut"]

        # The card of a run is its item, found by the work or, for live work, by the item's key.
        async def card(open_work: str) -> list[str]:
            found = [
                [r["key"] for r in await rows(env, ledger, block_id, open_work=open_work)]
                for block_id in ("run_item", "run_item_today")
            ]
            assert found[0] == found[1]
            return found[0]

        assert await card("conv:open") == await card("tracker:open") == ["tracker:open"]
        assert await card("conv:gone") == await card("") == []

        # Still to read: what asks for something and no open item shows any more.
        assert {r["work_id"] for r in await rows(env, ledger, "results")} == {
            "conv:closing",
            "conv:cut",
        }
        await mark("result_seen")
        assert {r["work_id"] for r in await rows(env, ledger, "results")} == {"conv:cut"}
        await mark("result_unseen")
        assert len(await rows(env, ledger, "results")) == 2
        # The close of a conversation repeats no result; a new answer is unread again.
        await mark("result_seen")
        seen = next(
            r["revision"]
            for r in await rows(env, ledger, "agent_runs")
            if r["work_id"] == "conv:closing"
        )
        await finish("conv:closing", "tracker:closing", "")
        assert {r["work_id"] for r in await rows(env, ledger, "results")} == {"conv:cut"}
        # Undo of Seen still finds the answer after the close.
        await action(env, ledger, "result_unseen", work_id="conv:closing", revision=seen)
        assert len(await rows(env, ledger, "results")) == 2
        await finish("conv:closing", "tracker:closing", "Can you confirm?")
        assert len(await rows(env, ledger, "results")) == 2
        # Seen on a page that still showed the earlier answer does not hide the new one.
        await action(env, ledger, "result_seen", work_id="conv:closing", revision="1")
        assert len(await rows(env, ledger, "results")) == 2


async def test_a_quick_filter_is_saved_renamed_and_removed(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        mine = json.dumps({"facets": {"f_owner": ["me"]}, "search": "", "params": {}})

        async def saved() -> list[tuple[str, str]]:
            found = await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT id, name FROM w.filters WHERE page = 'board' ORDER BY id",
            )
            return [(r["id"], r["name"]) for r in found["rows"]]

        async def save(id: str, name: str, filter: str = mine, page: str = "board") -> None:
            step = template()["actions"]["save_filter"]["workflow"]["steps"][0]
            await sql(
                env,
                owner_actor(OWNER),
                ledger,
                step["tool_call"]["args"]["sql"],
                id=id,
                page=page,
                name=name,
                filter=filter,
            )

        await save("a", "Mine")
        await save("a", " Only mine ")
        assert await saved() == [("a", "Only mine")]
        # An agent asked for one writes it with the statement of setup.md.
        await sql(
            env,
            agent(),
            ledger,
            "INSERT INTO w.filters (id, page, name, filter, created_at, updated_at) VALUES "
            "('b', 'board', $name, CAST($filter AS JSON), now(), now())",
            name="Requests",
            filter='{"facets": {"f_kind": ["Request"]}, "search": "", "params": {}}',
        )
        for id, name, text, page in (
            ("c", "only MINE", mine, "board"),
            ("c", "", mine, "board"),
            ("c", "n" * 41, mine, "board"),
            ("c", "New", mine, "elsewhere"),
            ("c", "New", '{"facets": {}, "search": " ", "params": {}}', "board"),
            ("c", "New", '{"facets": {"colour": ["red"]}}', "board"),
            ("c", "New", '{"facets": {"f_owner": "me"}}', "board"),
            ("c", "New", "[1]", "board"),
            # What the page's own panel cannot show, or what narrows nothing.
            ("c", "New", '{"facets": {}, "params": {"board_view": "all"}}', "agents"),
            ("c", "New", '{"facets": {"col": ["ready"]}}', "overview"),
            ("c", "New", '{"facets": {"f_owner": []}}', "board"),
            ("c", "New", '{"facets": {"f_owner": [null]}}', "board"),
        ):
            with pytest.raises(AssertionError):
                await save(id, name, text, page)
        assert await saved() == [("a", "Only mine"), ("b", "Requests")]
        await action(env, ledger, "remove_filter", id="a")
        assert await saved() == [("b", "Requests")]


async def test_an_item_tells_its_history_and_source_in_words(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(env, cfg=board_config())
        ledger = resources["ledger"]
        code = "tracker:0f9eb395-7dff-4784-8c58-61c4b135f4b0"
        item = {**ISSUE, "key": code, "title": "Answer the question"}
        for change in ({}, {"waiting_on": "alice"}, {"waiting_on": "bob"}):
            await sweep(env, ledger, [{**item, **change}], ["tracker", "mail"])
        history = await sql(
            env, agent(), ledger, "SELECT kind, text FROM w.item_history WHERE key = $key", key=code
        )
        assert [r["kind"] for r in history["rows"]] == ["new"]
        await sweep(env, ledger, [{**item, "status": "closed"}], ["tracker", "mail"])
        await sweep(env, ledger, [item], ["tracker", "mail"])

        (row,) = [r for r in await rows(env, ledger, "board", board_view="all") if r["key"] == code]
        said = [(h["actor"], h["text"]) for h in json.loads(row["history"])]
        assert said == [
            ("", "Needs you · Assigned to you"),
            ("", "Closed"),
            ("", "Added to the board"),
        ]
        assert "0f9eb395" not in row["source_label"]
        assert row["source_label"].startswith("Tracker")


async def test_old_history_entries_read_in_words(tmp_path: Path) -> None:
    """Entries as earlier versions wrote them; the log keeps them as they are."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = board_config() | {
            "kinds": [{"kind": "parcel", "family": "task", "statuses": [
                {"status": "on_its_way", "lane": "watch", "label": "On its way"},
                {"status": "at_door", "lane": "needs_you"},
            ]}]
        }  # fmt: skip
        _configuration, resources = await set_up(env, cfg=cfg)
        ledger = resources["ledger"]
        key = "tracker:words"
        await sweep(env, ledger, [{**ISSUE, "key": key, "title": "Parcel"}], ["tracker", "mail"])
        old = [
            ("changed", "needs_you -> watch · on_its_way", "Watch · On its way"),
            ("changed", "watch -> watch · on_its_way", None),
            ("changed", "watch -> watch · long_gone_code", None),
            ("changed", "watch -> needs_you · at_door", "Needs you"),
            ("changed", "needs_you -> waiting · long_gone_code", "Waiting on others"),
            ("retired", "waiting -> done · long_gone_code", "Closed"),
            ("run", "Work finished follow_up: done", "Work finished"),
            ("run", "Work finished follow_up: failed", "Work finished · failed"),
            ("watch_met", "Parcel 7 · on_its_way", "Parcel 7 · On its way"),
            ("watch_met", "Parcel 7 · long_gone_code", "Parcel 7"),
            ("person", "Moved to next", "Moved to Next up"),
            ("person", "promise kept: call back", "promise kept: call back"),
            ("person", "Tracked elsewhere: more", "Tracked elsewhere: more"),
        ]
        await sql(
            env,
            agent(),
            ledger,
            ["DELETE FROM w.log WHERE key = $key"]
            + [
                f"INSERT INTO w.log VALUES (now() + INTERVAL {n} SECOND, $key, current_actor(), '{kind}', '{text}')"
                for n, (kind, text, _) in enumerate(old)
            ],
            key=key,
        )
        (row,) = [r for r in await rows(env, ledger, "board", board_view="all") if r["key"] == key]
        said = [h["text"] for h in json.loads(row["history"])][::-1]
        assert said == [words for _, _, words in old if words]
        kept = await sql(
            env, agent(), ledger, 'SELECT text FROM w.log WHERE key = $key ORDER BY "at"', key=key
        )
        assert [r["text"] for r in kept["rows"]] == [text for _, text, _ in old]


async def test_a_reminder_brings_an_item_back_also_after_its_source_closed_it(
    tmp_path: Path,
) -> None:
    """ "Remind me next week" after a reply: the source calls the item answered by then."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        _configuration, resources = await set_up(
            env, cfg=board_config() | {"curation": {"next_up_max": 1}}
        )
        ledger = resources["ledger"]
        items = [
            {**ISSUE, "key": f"tracker:{name}", "title": name.title()}
            for name in ("asked", "plain", "early", "lost")
        ]
        await sweep(env, ledger, items, ["tracker", "mail"])

        async def shown() -> dict[str, str | None]:
            found = await sql(
                env, owner_actor(OWNER), ledger, "SELECT key, bucket, why FROM w.board_focus"
            )
            return {r["key"]: r["why"] for r in found["rows"] if r["bucket"] == "next"}

        async def snooze(name: str, remind: str = "") -> None:
            await action(
                env,
                ledger,
                "snooze",
                key=f"tracker:{name}",
                until="2100-01-04T08:00:00+00:00",
                remind=remind,
            )

        await snooze("asked", " Look at the question ")
        await snooze("plain")
        await snooze("lost", "Ask again")
        await snooze("early", "Not needed after all")
        assert await shown() == {}

        # The reply went out: the source has three finished now and no longer lists the fourth.
        done = [{**item, "status": "closed"} for item in items[:3]]
        await sweep(env, ledger, done, ["tracker", "mail"])
        # Marked Done by the person: that ends its reminder.
        await action(env, ledger, "done", key="tracker:early")
        assert await shown() == {}

        # Put into a column while it waits: the reminder is the later decision.
        await action(env, ledger, "move_column", key="tracker:asked", column="backlog")

        # Next week comes.
        await sql(
            env,
            agent(),
            ledger,
            [
                "UPDATE w.items SET snoozed_until = now() - INTERVAL 1 MINUTE WHERE snoozed_until IS NOT NULL",
                'UPDATE w.reminders SET "at" = now()',
            ],
        )
        await sweep(env, ledger, done, ["tracker", "mail"])
        # Both, although Next up is set to show one: the person asked for each.
        assert await shown() == {
            "tracker:asked": "Look at the question",
            "tracker:lost": "Ask again",
        }
        board = {r["key"]: r["col"] for r in await rows(env, ledger, "board", board_view="all")}
        assert board["tracker:asked"] == board["tracker:lost"] == "ready"

        # Moved once it is due: that stays.
        await action(env, ledger, "move_column", key="tracker:lost", column="in_progress")
        board = {r["key"]: r["col"] for r in await rows(env, ledger, "board", board_view="all")}
        assert (board["tracker:asked"], board["tracker:lost"]) == ("ready", "in_progress")

        await action(env, ledger, "done", key="tracker:asked")
        await action(env, ledger, "done", key="tracker:lost")
        assert await shown() == {}
        board = {r["key"]: r["col"] for r in await rows(env, ledger, "board", board_view="all")}
        assert board["tracker:asked"] == board["tracker:lost"] == "done"
