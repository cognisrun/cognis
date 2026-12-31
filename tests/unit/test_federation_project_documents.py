"""A member on another instance uses a document of the project like the members there.

Alice has the project, dora takes part in it on the same instance, and bob on another one.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest
from sqlalchemy import select

from cognis.core.federation.streams import StreamLimits
from cognis.store.federation_models import FederatedPrincipalRow
from cognis.store.models import ArtifactRecordRow, DeliverableRow
from cognis.store.queries import disable_user
from tests.unit.federation_documents_env import Person
from tests.unit.federation_projects_env import SECRET, Garden, Member
from tests.unit.scripted_services import Services
from tests.unit.test_federation_documents import Sent, comment, reply
from tests.unit.test_federation_projects import (
    both_databases,
    join,
    people,  # noqa: F401 - fixture
    services,  # noqa: F401 - fixture
)
from tests.unit.test_federation_two_instances import (
    ADMIN,
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
)


def at(revision: str | None) -> dict[str, Any]:
    return {} if revision is None else {"params": {"revision": revision}}


@both_databases
@pytest.mark.parametrize("role", ["viewer", "member"])
async def test_a_document_has_its_history_and_its_discussions(
    people: tuple[Garden, Person, Person],  # noqa: F811
    role: str,
) -> None:
    garden, bob, carol = people
    alice, dora = garden.alice, garden.dora
    member = await join(garden, bob, role)

    async def plan(text: str, supersedes: str | None = None) -> str:
        rich = {"title": "Compost", "blocks": [{"type": "markdown", "content": text}]}
        return await alice.publish(
            rich, supersedes=supersedes, text=text, project_id=garden.project_id
        )

    private = await plan(f"{SECRET} draft")
    first = await plan("Leaves", private)
    second = await plan("Leaves and straw", first)
    # From a time when a revision could have another project than the next one: it was hers
    # alone before the document came into the project.
    async with garden.app.state.session_factory() as session:
        row = await session.get(DeliverableRow, private)
        row.project_id = None
        await session.commit()
    context = {"kind": "standalone"}

    async def resolve(person: Person, ref: str) -> Any:
        about = {"source": {"kind": "document", "content_ref": ref}, "context": context}
        return await person.ask("POST", "/feedback/sources/resolve", json=about)

    said = {**comment(await resolve(alice, private), f"{SECRET} doubt"), "context": context}
    await alice.ask("POST", "/feedback/threads", json={**said, "audience": "internal"})

    [listed] = [
        document
        for document in (await member.ask("/documents"))["items"]
        if document["title"] == "Compost"
    ]
    item = listed["item_id"]
    # Both have the same history.
    hers = (await dora.ask("GET", f"/deliverables/{second}/revisions"))["revisions"]
    his = (await bob.ask("GET", bob.document(item, "revisions")))["items"]
    assert [(r["deliverable_id"], r["is_latest"]) for r in hers] == [(second, True), (first, False)]
    assert [(r["content_ref"], r["is_latest"]) for r in his] == [(second, True), (first, False)]
    source = bob.document(item, "source")
    for ref, text in ((first, "Leaves"), (second, "Leaves and straw"), (None, "Leaves and straw")):
        shown = await bob.ask("GET", source, **at(ref))
        assert shown["rich_payload"]["blocks"][0]["content"] == text
    old = await bob.ask("GET", source, **at(first))
    assert (old["content_ref"], old["is_latest"]) == (first, False)

    # What was written before is there for neither of them, and answers like a revision that
    # does not exist.
    assert (await dora.call("GET", f"/deliverables/{private}")).status_code == 404
    parts = ("source", "definition", "revisions", "threads", "sources/resolve", "source/download")
    for revision in (private, garden.shared["document"], f"dlv_{'0' * 32}"):
        for part in parts:
            refused = await bob.call("GET", bob.document(item, part), **at(revision))
            answer = (refused.status_code, refused.json()["detail"]["code"])
            assert answer == (404, "revision_not_found"), (revision, part)
    # Not even when his instance asks for its text without naming it as the revision.
    reference = f"documents/{member.grant_id}-{private}"
    scope = "%7B%22kind%22%3A%22whole%22%7D"
    texts = [
        await member.send(f"{reference}/sources/text?content_ref={ref}&scope={scope}")
        for ref in (private, f"dlv_{'0' * 32}")
    ]
    assert texts[0].status in {404, 422}
    assert (texts[0].status, texts[0].body) == (texts[1].status, texts[1].body)

    # A discussion about an older revision, in which everybody hears of the others.
    threads = bob.document(item, "threads")
    assert (await bob.ask("GET", threads))["items"] == []
    resolved = await bob.ask("GET", bob.document(item, "sources/resolve"), **at(first))
    assert resolved["capabilities"]["comment"] is True
    async with bob.opens(item) as window, dora.opens(second) as doras:
        # The first news is about what may have been said before.
        await window.hears(lambda event: event["comments_changed"])
        await bob.ask("POST", threads, json=comment(resolved, "Only leaves?"), **at(first))
        await doras.hears(lambda event: event["comments_changed"])
        subject = (await resolve(dora, second))["subject_id"]
        [doras_view] = (await dora.ask("GET", f"/feedback/subjects/{subject}/threads"))["items"]
        assert doras_view["anchor"]["source"]["content_ref"] == first
        assert doras_view["entries"][0]["author"]["handle"] == bob.handle
        await window.hears(lambda event: event["comments_changed"])
        await dora.ask(
            "POST",
            f"/feedback/threads/{doras_view['thread_id']}/entries",
            json={**reply(doras_view, "Straw came later."), "context": context},
        )
        await window.hears(lambda event: event["comments_changed"])
    [thread] = (await bob.ask("GET", threads))["items"]
    assert [entry["body"] for entry in thread["entries"]] == ["Only leaves?", "Straw came later."]
    entries = f"threads/{thread['thread_id']}/entries"
    await bob.ask("POST", bob.document(item, entries), json=reply(thread, "I see."))
    [thread] = (await bob.ask("GET", threads, **at(first)))["items"]
    assert [entry["body"] for entry in thread["entries"]][-1] == "I see."
    everything = json.dumps([his, thread, resolved])
    assert SECRET not in everything and "@example.com" not in everything
    assert "Dora Example" in everything

    # An open document stays open while others come and go, and ends at once with the project.
    events = garden.app.state.federated_document_events
    events.limits = StreamLimits(check_seconds=60, pause_seconds=0)
    async with bob.opens(item) as window:
        await window.hears()
        [stream] = events._places.held
        await garden.remove(await garden.add(carol))
        await dora.ask(
            "POST",
            f"/feedback/threads/{thread['thread_id']}/entries",
            json={**reply(thread, "And bark."), "context": context},
        )
        await window.hears(lambda event: event["comments_changed"])
        assert events._places.held == {stream} and not stream.ended.is_set()
        await garden.remove(member.grant_id)
        await window.hears(lambda event: event["unavailable"])
        assert stream.ended.is_set()
    for part in ("revisions", "source", "threads"):
        for revision in (None, first):
            ended = await bob.call("GET", bob.document(item, part), **at(revision))
            answer = (ended.status_code, ended.json()["detail"]["code"])
            assert answer == (410, "no_longer_shared"), (part, revision)


@both_databases
async def test_a_document_from_another_project_brings_the_revisions_that_came_along(
    people: tuple[Garden, Person, Person],  # noqa: F811
) -> None:
    garden, bob, _ = people
    alice, dora = garden.alice, garden.dora
    member = await join(garden, bob)
    chat = await garden.chat(alice, "Seeds", "project", garden.other_id)
    revisions: list[str] = []
    for text in ("Beans", "Beans and kale", "Beans, kale and leek"):
        rich = {"title": "Seeds to buy", "blocks": [{"type": "markdown", "content": text}]}
        before = revisions[-1] if revisions else None
        revisions.append(
            await alice.publish(rich, supersedes=before, text=text, project_id=garden.other_id)
        )
    lineage = f"{member.project_id}-{revisions[0]}"

    async def seen() -> list[str]:
        """Return the revisions that dora can open, which have to be the same for bob."""
        hers = [
            revision
            for revision in revisions
            if (await dora.call("GET", f"/deliverables/{revision}")).status_code == 200
        ]
        for revision in revisions:
            for part in ("source", "definition"):
                answer = await bob.call("GET", bob.document(lineage, part), **at(revision))
                assert (answer.status_code == 200) == (revision in hers), (revision, part)
        if hers:
            listed = (await bob.ask("GET", bob.document(lineage, "revisions")))["items"]
            assert [entry["content_ref"] for entry in reversed(listed)] == hers
        return hers

    assert await seen() == []
    # It belongs to a chat, and that chat gets another project.
    async with garden.app.state.session_factory() as session:
        for revision in revisions:
            row = await session.get_one(DeliverableRow, revision)
            row.conversation_id = chat
        await session.commit()
    await alice.ask("PATCH", f"/conversations/{chat}", json={"project_id": garden.project_id})
    assert await seen() == revisions
    # From a time when a move did not take every revision along.
    async with garden.app.state.session_factory() as session:
        row = await session.get_one(DeliverableRow, revisions[0])
        row.project_id, row.conversation_id = garden.other_id, None
        await session.commit()
    assert await seen() == revisions[1:]


@both_databases
async def test_a_file_has_the_history_that_members_here_see(
    people: tuple[Garden, Person, Person],  # noqa: F811
) -> None:
    garden, bob, _ = people
    alice, dora = garden.alice, garden.dora
    member = await join(garden, bob, "viewer")
    texts = [f"{SECRET} beans", "Kale", "Kale and leek"]
    private, first, second = [
        await alice.publish_file(text.encode(), "text/markdown", "seeds.md") for text in texts
    ]
    async with garden.app.state.session_factory() as session:
        for number, ref in enumerate((private, first, second)):
            row = await session.get_one(ArtifactRecordRow, ref)
            row.lineage_id, row.revision = private, number + 1
            row.supersedes_artifact_id = (None, private, first)[number]
            # From a time when a revision could have another project than the next one.
            row.project_id = garden.project_id if number else None
        await session.commit()
    [listed] = [
        document
        for document in (await member.ask("/documents"))["items"]
        if document["title"] == "seeds.md"
    ]
    item = listed["item_id"]
    hers = (await dora.ask("GET", f"/artifacts/{second}/revisions"))["revisions"]
    his = (await bob.ask("GET", bob.document(item, "revisions")))["items"]
    assert {entry["artifact_id"] for entry in hers} == {first, second}
    assert [(entry["content_ref"], entry["is_latest"]) for entry in his] == [
        (second, True),
        (first, False),
    ]
    download = bob.document(item, "source/download")
    for ref, text in ((first, texts[1]), (second, texts[2]), (None, texts[2])):
        assert (await bob.call("GET", download, **at(ref))).text == text
        assert (await bob.ask("GET", bob.document(item, "source"), **at(ref)))["content_ref"] == (
            ref or second
        )
    # The one from before answers like one that does not exist, for dora and for bob.
    missing = f"art_{'0' * 32}"
    for ref in (private, missing):
        assert (await dora.call("GET", f"/artifacts/{ref}/bytes")).status_code == 404
    for part in ("source", "source/download", "revisions", "threads"):
        answers = [
            await bob.call("GET", bob.document(item, part), **at(ref)) for ref in (private, missing)
        ]
        assert [answer.status_code for answer in answers] == [404, 404], part
        assert answers[0].json()["detail"]["code"] == "revision_not_found", part
        assert answers[0].json()["detail"] == answers[1].json()["detail"], part


NOTES = """
CREATE TABLE items (id TEXT, title TEXT);
INSERT INTO items VALUES ('roof', 'Mend the roof');
CREATE TABLE notes (id TEXT, item_id TEXT, text TEXT, author TEXT, created_at TIMESTAMPTZ,
    edited_at TIMESTAMPTZ);
"""
SHOWN = """
SELECT i.id AS id, i.title AS title,
  (SELECT CAST(to_json(list({'id': n.id, 'text': n.text,
     'author': regexp_replace(n.author, '^user:', ''), 'at': CAST(n.created_at AS VARCHAR),
     'edited': n.edited_at IS NOT NULL, 'internal': n.author} ORDER BY n.created_at)) AS VARCHAR)
   FROM w.notes n WHERE n.item_id = i.id) AS notes,
  (SELECT string_agg(n.text, ' ') FROM w.notes n WHERE n.item_id = i.id) AS f_notes
FROM w.items i
"""


def step(ledger: str, inputs: tuple[str, ...], *sql: str) -> dict[str, Any]:
    return {
        "label": "Note",
        "inputs": {name: {"type": "text", "max_length": 200} for name in inputs},
        "workflow": {
            "steps": [
                {
                    "name": "save",
                    "type": "tool_call",
                    "tool_call": {
                        "tool": "data_sql",
                        "allow_side_effects": True,
                        "args": {
                            "sources": {"w": ledger},
                            "params": {name: f"{{{{ inputs.{name} }}}}" for name in inputs},
                            "sql": list(sql),
                            "commit": "note",
                        },
                    },
                }
            ]
        },
    }


async def board(owner: Person, project_id: str, path: Path) -> str:
    """Publish a list whose items have private notes, as the Work board has them."""
    with duckdb.connect(str(path / "ledger.duckdb")) as db:
        db.execute(NOTES)
    ledger = await owner.publish_file(
        (path / "ledger.duckdb").read_bytes(), "application/x-duckdb", "ledger.duckdb"
    )
    own = "SELECT 1 FROM w.notes WHERE id = $id AND author = current_actor()"
    guard = f"SELECT CASE WHEN NOT EXISTS ({own}) THEN error('not yours') END"
    notes = {
        "list_column": "notes",
        "search_column": "f_notes",
        "add": {"run": "note", "text_input": "text"},
        "edit": {"run": "note_edit", "id_input": "id", "text_input": "text"},
    }
    return await owner.publish(
        {
            "title": "Work",
            "data_sources": {"w": {"artifact": ledger}},
            "actions": {
                "note": step(
                    ledger,
                    ("text",),
                    "INSERT INTO w.notes SELECT 'note:' || CAST(epoch_us(now()) AS VARCHAR), "
                    "'roof', $text, current_actor(), now(), NULL",
                ),
                "note_edit": step(
                    ledger,
                    ("id", "text"),
                    guard,
                    "UPDATE w.notes SET text = $text, edited_at = now() WHERE id = $id",
                ),
            },
            "blocks": [
                {
                    "type": "data_table",
                    "layout": "items",
                    "row_key": "id",
                    "columns": [
                        {"key": name, "label": name} for name in ("id", "title", "notes", "f_notes")
                    ],
                    "rows": {"query": SHOWN},
                    "item": {"title_column": "title", "detail": {"notes": notes}},
                }
            ],
        },
        project_id=project_id,
    )


class Reader:
    """Somebody who has the list open, here or on another instance."""

    def __init__(self, person: Person, ref: str, item: str | None = None) -> None:
        self.person, self.ref, self.item = person, ref, item

    async def row(self) -> dict[str, Any]:
        path = f"/deliverables/{self.ref}/data"
        if self.item is not None:
            path = self.person.document(self.item, "data")
        blocks = (await self.person.ask("GET", path))["blocks"].values()
        [[row]] = [block["fields"]["rows"] for block in blocks]
        found: dict[str, Any] = row
        return found

    async def notes(self) -> list[tuple[str, str, str | None, bool]]:
        return [
            (note["text"], note["author"], note.get("author_handle"), note["mine"])
            for note in (await self.row())["notes"]
        ]

    async def run(self, action: str, **inputs: str) -> str:
        """Run an action and return how it ended."""
        runs, params = f"/deliverables/{self.ref}/actions/{action}/runs", {}
        if self.item is not None:
            runs = self.person.document(self.item, f"actions/{action}/runs")
            params = {"deliverable_id": self.ref}
        wanted = {"idempotency_key": uuid4().hex, "inputs": inputs}
        run_id = (await self.person.ask("POST", runs, params=params, json=wanted))["run_id"]
        path = f"/deliverables/{self.ref}/action-runs/{run_id}"
        if self.item is not None:
            path = self.person.document(self.item, f"action-runs/{run_id}")
        async with asyncio.timeout(60):
            while (run := await self.person.ask("GET", path))["completed_at"] is None:
                await asyncio.sleep(0.1)
        return str(run["status"])


@both_databases
async def test_private_notes_are_for_the_people_of_the_project_wherever_they_are(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob, "viewer")
    ref = await board(garden.alice, garden.project_id, tmp_path)
    # Carol has the document, and nothing of the project.
    page = await garden.alice.share(ref, carol.handle, allow_comments=True, allow_actions=True)
    alone = Reader(carol, ref, await carol.receive(page["remote"][0]["grant_id"]))
    alice, dora = Reader(garden.alice, ref), Reader(garden.dora, ref)
    elsewhere = Reader(bob, ref, f"{member.project_id}-{ref}")
    sent = Sent(garden.alice.home, monkeypatch)

    assert await alice.run("note", text="Ask the neighbour") == "completed"
    assert await dora.run("note", text="He is away") == "completed"
    assert await elsewhere.run("note", text="I have a ladder") == "completed"
    # Everybody reads them all, with a name for whoever is not on their own instance.
    texts = ("Ask the neighbour", "He is away", "I have a ladder")
    hers, doras, bobs = garden.alice, garden.dora, ("Bob Example", bob.handle)
    assert await alice.notes() == [
        (texts[0], hers.email, None, True),
        (texts[1], doras.email, None, False),
        (texts[2], *bobs, False),
    ]
    assert [mine for *_, mine in await dora.notes()] == [False, True, False]
    assert await elsewhere.notes() == [
        (texts[0], "Alice Example", hers.handle, False),
        (texts[1], "Dora Example", doras.handle, False),
        (texts[2], *bobs, True),
    ]
    assert (await elsewhere.row())["f_notes"] == " ".join(texts)
    # What the app keeps with a note besides stays there, and so does every address.
    [note, *_] = (await elsewhere.row())["notes"]
    assert note.keys() == {"id", "text", "at", "edited", "author", "author_handle", "mine"}

    # Each one changes only their own.
    [first, _, third] = (await elsewhere.row())["notes"]
    assert await elsewhere.run("note_edit", id=third["id"], text="I have two") == "completed"
    assert await elsewhere.run("note_edit", id=first["id"], text="Never mind") == "failed"
    assert await dora.run("note_edit", id=third["id"], text="Never mind") == "failed"
    assert [text for text, *_ in await alice.notes()] == [*texts[:2], "I have two"]

    # Whoever has only the document learns nothing, not even of a note of her own.
    assert await alone.run("note", text="Hello from outside") == "completed"
    # Her own run repeats what she wrote. What she reads of the document does not.
    told = len(sent.said)
    row = await alone.row()
    assert (row["title"], row["notes"], row["f_notes"]) == ("Mend the roof", None, None)
    for text in (*texts, "Hello from outside"):
        assert text.encode() not in sent.said[told:], text
    # An account that is no longer there has no name for others, and still no address.
    async with garden.app.state.session_factory() as session:
        await disable_user(session, doras.email, ADMIN)
        await session.commit()
        ids = (await session.scalars(select(FederatedPrincipalRow.principal_id))).all()
    assert (await elsewhere.notes())[1] == (texts[1], "Someone", "", False)
    assert "@example.com" not in sent.said.decode(errors="replace")
    # People here read nobody's ID either.
    authors = [author for _, author, *_ in await alice.notes()]
    assert ids and not [name for name in ids if name in " ".join(authors)]


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_document_that_a_chat_shows_has_no_notes(
    people: tuple[Garden, Person, Person],  # noqa: F811
    tmp_path: Path,
) -> None:
    """It can be read, but who reads it is not one of the people of its own project."""
    garden, bob, _ = people
    member: Member = await join(garden, bob)
    ref = await board(garden.alice, garden.project_id, tmp_path)
    alice, here = Reader(garden.alice, ref), Reader(garden.dora, ref)
    elsewhere = Reader(bob, ref, f"{member.project_id}-{ref}")
    assert await alice.run("note", text="Ask the neighbour") == "completed"
    for reader in (alice, here, elsewhere):
        assert [text for text, *_ in await reader.notes()] == ["Ask the neighbour"]
    async with garden.app.state.session_factory() as session:
        document = await session.get_one(DeliverableRow, ref)
        document.project_id, document.conversation_id = None, garden.shared["chat"]
        await session.commit()
    assert [text for text, *_ in await alice.notes()] == ["Ask the neighbour"]
    for reader in (here, elsewhere):
        row = await reader.row()
        assert (row["title"], row["notes"], row["f_notes"]) == ("Mend the roof", None, None)
    refused = await bob.call(
        "POST",
        bob.document(f"{member.project_id}-{ref}", "actions/note/runs"),
        params={"deliverable_id": ref},
        json={"idempotency_key": uuid4().hex, "inputs": {"text": "Mine"}},
    )
    assert refused.status_code == 403, refused.text
