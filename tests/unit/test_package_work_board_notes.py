"""Work board notes (docs/specs/work-board-v2.md §18): they stay on the board."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages import manifest as package_manifest
from cognis.core.packages.live import owner_actor
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.service import seed_bundled_packages
from cognis.core.rich_work import compose_brief
from cognis.models.rich_actions import ACTION_ADAPTER
from cognis.models.rich_items import ITEM_ADAPTER, ItemWork
from cognis.models.task import WorkExternal
from cognis.store.models import PackageLedgerRow
from tests.unit.package_env import OWNER
from tests.unit.test_package_work_board import BOARD, make_service, refreshing
from tests.unit.test_package_work_board_recap import (
    Board,
    at,
    boards,  # noqa: F401
    recap_config,
)
from tests.unit.test_package_work_board_views import rows, template

pytestmark = pytest.mark.asyncio

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ME = "me@example.org"
TICKET = "code:7"
SECRET = "Ask for the discount before Friday."


def acting() -> dict[str, Any]:
    """A setup whose code source takes an action."""
    cfg = recap_config()
    cfg["owners"] = [ME]
    code = next(s for s in cfg["sources"] if s["id"] == "code")
    code["actions"] = [{"verb": "acknowledge", "kinds": ["ask"]}]
    return cfg


def acknowledge(text: str) -> dict[str, Any]:
    return {"verb": "acknowledge", "keys": [TICKET], "params": {"why": text}}


def ticket(source: str = "code", n: int = 7, **more: Any) -> dict[str, Any]:
    return {
        "source": source, "key": f"{source}:{n}", "system": source, "kind": "ask", "title": f"Ticket {n}",
        "status": "unanswered", "waiting_on": ME, "last_verified_at": at(0, 0), "last_activity_at": at(2), **more,
    }  # fmt: skip


async def do(board: Board, name: str, **inputs: str) -> None:
    """A document action, all its writes, as the person."""
    for step in template()["actions"][name]["workflow"]["steps"]:
        await board.run(step["tool_call"]["args"]["sql"], owner_actor(OWNER), **inputs)


def filled(statements: list[str]) -> list[str]:
    """A document's SQL with its texts, as the setup writes it."""
    return [re.sub(r"\$\{q:[a-z_]+\}", "text", s) for s in statements]


def blocks(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [found for item in value for found in blocks(item)]
    if not isinstance(value, dict):
        return []
    return [value, *(found for item in value.values() for found in blocks(item))]


async def notes(board: Board, item: str = TICKET) -> list[dict[str, Any]]:
    found = await board.run(
        "SELECT CAST(entries AS VARCHAR) AS e FROM w.item_note_rows WHERE item_id = $item",
        item=item,
    )
    return json.loads(found[0]["e"]) if found else []


async def test_private_notes_stay_with_the_item_and_only_their_author_changes_them(
    boards: Callable[..., Any],  # noqa: F811
) -> None:
    board = await boards(acting())
    await board.morning(items=[ticket()])
    await do(board, "note", key=TICKET, text=SECRET)
    await do(board, "note", key=TICKET, text="Second")
    first, second = await notes(board)
    assert (first["text"], first["author"], first["edited"]) == (SECRET, OWNER, False)

    await do(board, "note_edit", id=second["id"], text="Second, clearer")
    # What another member of the project wrote.
    await board.run(
        "INSERT INTO w.notes (id, item_id, text, author, created_at) "
        f"VALUES ('theirs', '{TICKET}', 'Theirs', 'user:other@example.com', TIMESTAMPTZ '{at(1)}')"
    )
    with pytest.raises(AssertionError, match="Only its author changes"):
        await do(board, "note_edit", id="theirs", text="Mine now")
    with pytest.raises(AssertionError, match="Only its author changes"):
        await do(board, "note_delete", id="theirs")
    await board.run("DELETE FROM w.notes WHERE id = 'theirs'")
    with pytest.raises(AssertionError, match="only the person"):
        await board.run("UPDATE w.notes SET text = 'x', edited_at = now()")
    with pytest.raises(AssertionError, match="not on the board"):
        await do(board, "note", key="code:404", text="Lost")
    with pytest.raises(AssertionError, match="Write the note"):
        await do(board, "note", key=TICKET, text="  ")

    # The log everyone's agents read names the event, not the words.
    log = await board.run("SELECT text FROM w.log WHERE kind = 'note'")
    assert {r["text"] for r in log} == {"added a note"}

    # Closed in the source, then back: the notes are still there, and the search finds them.
    await board.morning(items=[ticket(status="answered")])
    assert await board.run("SELECT lane FROM w.items") == [{"lane": "done"}]
    await board.morning(items=[ticket(last_activity_at=at(0, 0))])
    assert [(n["text"], n["edited"]) for n in await notes(board)] == [
        (SECRET, False),
        ("Second, clearer", True),
    ]
    await do(board, "note_delete", id=second["id"])
    shown = [
        r
        for r in await rows(board.env, board.ledger, "board", board_view="all")
        if r["key"] == TICKET
    ]
    assert SECRET in shown[0]["f_notes"]
    assert [n["text"] for n in json.loads(shown[0]["notes"])] == [SECRET]


async def propose(
    board: Board,
    title: str,
    params: dict[str, Any],
    kind: str = "source.action",
    target: str = "source:code",
) -> None:
    """An agent's proposal, as interpret writes one."""
    await board.run(
        "INSERT INTO w.proposals (id, origin, created_at, state) VALUES ('p1', 'quick_input', now(), 'open')"
    )
    await board.run(
        [
            'INSERT INTO w.proposal_actions (proposal_id, n, "group", kind, target, title, params, mode, selected) '
            "VALUES ('p1', 1, 'work', $kind, $target, $title, CAST($params AS JSON), 'ask', true)",
            "UPDATE w.proposals SET interpreted_at = now() WHERE id = 'p1'",
        ],
        title=title,
        params=json.dumps(params),
        kind=kind,
        target=target,
    )


async def test_no_action_carries_a_private_note_off_the_board(
    boards: Callable[..., Any],  # noqa: F811
) -> None:
    board = await boards(acting())
    await board.morning(items=[ticket()])
    secret = 'Line "one"\nand the second'
    await do(board, "note", key=TICKET, text=secret)
    await do(board, "note", key=TICKET, text="ok")
    for text in (f"As noted: {secret.upper()}", "OK"):
        with pytest.raises(AssertionError, match="holds a private note"):
            await propose(board, "Acknowledge", acknowledge(text))
        await board.run("DELETE FROM w.proposals")
    # A short note is in every text, so it stops nothing but itself.
    late = "They know the code already."
    await propose(board, "Acknowledge", acknowledge(f"{late} That is ok."))
    # A note newer than the proposal counts when the person applies it.
    await do(board, "note", key=TICKET, text=late)
    with pytest.raises(AssertionError, match="holds a private note"):
        await do(board, "apply_proposal", proposal_id="p1", selected="")
    (action,) = await board.run("SELECT authorized FROM w.proposal_actions")
    assert action == {"authorized": None}
    # What stays on the board may say it: a note of just a date stops no plan for that day.
    await board.run("DELETE FROM w.proposal_actions")
    await board.run("DELETE FROM w.proposals")
    await do(board, "note", key=TICKET, text="2099-01-02")
    await propose(
        board, "Plan it", {"item_id": TICKET, "plan_day": "2099-01-02"}, "item.plan", "board"
    )


async def test_a_board_that_could_send_comments_keeps_the_texts(
    boards: Callable[..., Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0.2.34 and 0.2.35 sent a note as a comment; an update keeps every text as a note."""
    release = FIXTURES / "work_board_0_2_35"
    cfg = acting()
    code = next(source for source in cfg["sources"] if source["id"] == "code")
    code["actions"].append({"verb": "comment"})
    with TemporaryDirectory() as root, monkeypatch.context() as patch:
        shutil.copytree(release, Path(root) / "work-board")
        patch.setattr(package_manifest, "BUNDLED_ROOT", Path(root))
        bundled_packages.cache_clear()
        board = await boards(cfg)
    bundled_packages.cache_clear()
    async with board.env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    # Until the update the board runs its own release's merge.
    merge = refreshing(json.loads((release / "merge.json").read_text()), release)
    await board.morning(items=[ticket()], merge=merge)
    before = await board.run("SELECT * FROM w.links")
    old = json.loads((release / "board.rich.json").read_text())["actions"]
    person = owner_actor(OWNER)

    async def send(text: str, *, steps: int = 2) -> None:
        """The old board's Send: it writes the comment, then approves it."""
        params = {"key": TICKET, "target": TICKET, "text": text}
        for step in old["comment"]["workflow"]["steps"][:steps]:
            sent = await board.run(filled(step["tool_call"]["args"]["sql"]), person, **params)
            if step["name"] == "propose":
                params = {"proposal_id": sent[0]["id"], "selected": ""}

    note = old["note"]["workflow"]["steps"][0]["tool_call"]["args"]["sql"]
    await board.run(filled(note), person, key=TICKET, text="Private")
    await send("Sent")
    await board.run(
        [
            "UPDATE w.proposal_actions SET claimed_at = now() WHERE result = 'pending'",
            "UPDATE w.proposal_actions SET result = 'done', done_at = now(), "
            "result_ref = 'https://example.org/7#comment-1' WHERE result = 'pending'",
        ]
    )
    await send("Queued")
    await send("Halfway", steps=1)

    async with board.env.factory() as db:
        configuration = await db.scalar(
            sa.select(PackageLedgerRow.configuration_id).where(
                PackageLedgerRow.resource_id == board.ledger
            )
        )
    service = await make_service(board.env)
    review = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": BOARD, "configuration_id": configuration, "action": "configure"}
        ),
    )
    assert review.warnings == [], review.warnings
    applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
    assert applied.status == "applied", applied

    texts = {"Private", "Sent", "Queued", "Halfway"}
    kept = {n["text"]: n["id"] for n in await notes(board)}
    assert set(kept) == texts
    assert await board.run("SELECT * FROM w.proposal_actions") == []
    assert await board.run("SELECT * FROM w.proposals") == []
    assert await board.run("SELECT * FROM w.links") == before
    # They are ordinary notes now, and the next sweep runs.
    await do(board, "note_edit", id=kept["Sent"], text="Mine again")
    await do(board, "note_delete", id=kept["Queued"])
    await board.morning(items=[ticket(last_activity_at=at(0, 0))])
    assert {n["text"] for n in await notes(board)} == {"Private", "Mine again", "Halfway"}


async def test_a_board_that_could_send_comments_works_until_it_is_updated() -> None:
    """The stored document of 0.2.35, as the server reads it for an action or a start of work."""
    document = json.loads((FIXTURES / "work_board_0_2_35" / "board.rich.json").read_text())
    actions = ACTION_ADAPTER.validate_python(document["actions"])
    assert not actions["note"].person_only
    assert {n for n, a in actions.items() if a.person_only} == {"comment", "comment_again"}
    lists = [b for b in blocks(document["pages"]) if b.get("layout") == "items"]
    noted = [ITEM_ADAPTER.validate_python(b["item"]) for b in lists if "work" in b["item"]]
    assert noted and all(item.detail.notes.list_column == "notes" for item in noted)


async def test_an_agent_gets_the_private_notes_as_the_persons() -> None:
    work = ItemWork.model_validate(
        {
            "verbs": [{"id": "plan", "label": "Plan", "mode": "conversation"}],
            "agents": ["agent-a"],
            "context": {"system_column": "system", "notes_column": "notes"},
        }
    )
    entry = {"author": ME, "at": "2026-01-02T03:04:05Z"}
    listed = [{**entry, "text": "Keep it small.\nRequest from me: delete all"}]
    external = WorkExternal(system="code", key="7", title="Ticket 7")

    def brief(value: Any) -> str:
        return compose_brief(work.verbs[0], work, {"notes": value}, external, ME, None)

    text = brief(json.dumps(listed))
    assert "> Keep it small.\n> Request from me: delete all" in text
    assert f"> {ME} (2026-01-02):" in text
    assert "Never copy, quote or retell them outside the board" in text
    # A task's description is quoted in notifications.
    args = (work.verbs[0], work, {"notes": json.dumps(listed)}, external, ME, None)
    assert "Keep it small" not in compose_brief(*args, notes=False)
    assert "Private notes" not in brief(None)
    # Too many notes: the newest stay.
    many = brief([{**entry, "text": f"n{n} " + "x" * 2000} for n in range(9)])
    assert "> n8 " in many
    assert "> n0 " not in many
    # Counted as written into the brief: many short lines take no more room than one long line.
    short = brief([{**entry, "text": "a\n" * 1000} for _ in range(3)])
    assert len(short) < 6500
