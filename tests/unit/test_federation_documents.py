"""Documents between two complete applications over real TLS connections.

People use only the API of their own instance here, as their browsers do.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select

import cognis.core.cluster_signals as cluster_module
from cognis.api.held_streams import HeldStreamResponse
from cognis.core.cluster_signals import ClusterSignalService
from cognis.core.federation.identity import parse_handle
from cognis.core.federation.streams import StreamLimits
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationStream,
    FederationUnreachableError,
)
from cognis.core.feedback.primitives import Actor
from cognis.core.task_queue import TaskQueue
from cognis.runtime_context import RuntimeAccessContext, current_runtime_access_context
from cognis.store.federation_models import FederationGrantRow
from cognis.store.models import (
    Agent,
    AudioJobRow,
    Conversation,
    DeliverableActionRun,
    DirectTurnRequestRow,
    Session,
    StepRun,
    Task,
)
from cognis.store.queries import disable_user, enable_user, update_user
from cognis.tools.builtin.artifact_tools import ContentTools, handle_artifact_tool
from tests.unit.a2a_env import World, call, say
from tests.unit.federation_documents_env import (
    GREETING,
    INSTRUCTIONS,
    PROMPT,
    REPLICA_HEADER,
    TILE,
    Person,
    Window,
    by_header,
    family_tree,
    garden,
    png,
    runs_of,
)
from tests.unit.test_deliverable_exports import offline_bundle  # noqa: F401 - fixture
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import (
    ADMIN,
    Application,
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
    pair,  # noqa: F401 - fixture
    two_instances,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    """A scripted model, and stand-ins for Intaris and Mnemory, so that actions and chats run."""
    world = World()
    world.install(monkeypatch)
    return world


@pytest.fixture(autouse=True)
def no_execution(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs are only recorded here, except in tests with a :func:`world`.

    A task that starts calls Intaris, which does not run, inside a transaction. On SQLite nobody
    else can write meanwhile, and on a slow machine that takes longer than they wait.
    """
    if "world" in request.fixturenames:
        return

    async def start(self: TaskQueue) -> None:
        return None

    monkeypatch.setattr(TaskQueue, "start", start)


@pytest.fixture
async def people(pair: tuple[Application, Application]) -> tuple[Person, Person, Person]:  # noqa: F811
    """Alice on one instance, bob and carol on the other."""
    a, b = pair
    return (
        await Person(a, "alice").move_in(),
        await Person(b, "bob").move_in(),
        await Person(b, "carol").move_in(),
    )


def comment(source: dict[str, Any], body: str) -> dict[str, Any]:
    return {
        "creation_key": uuid4().hex,
        "body": body,
        "anchor": {
            "source_token": source["source_token"],
            "content_digest": source["content_digest"],
            "locator": {"kind": "whole"},
        },
    }


async def use_tool(person: Person, name: str, **arguments: Any) -> Any:
    """Let a person's own agent use an artifact tool in their chat."""
    state = person.home.app.state
    token = current_runtime_access_context.set(
        RuntimeAccessContext(
            user_email=person.email,
            agent_id=person.agent_id,
            agent_owner_email=person.email,
            conversation_id=person.conversation_id,
        )
    )
    try:
        return await handle_artifact_tool(
            name,
            arguments,
            llm=None,
            artifact_store=state.artifact_store,
            session_factory=state.session_factory,
            user_email=person.email,
            content_tools=ContentTools(
                lifecycle=None,  # type: ignore[arg-type]
                storage=None,  # type: ignore[arg-type]
                rules=None,  # type: ignore[arg-type]
                shared_documents=state.federation_sharing.documents,
            ),
            runtime_metadata={
                "agent_id": person.agent_id,
                "conversation_id": person.conversation_id,
            },
        )
    finally:
        current_runtime_access_context.reset(token)


@both_databases
async def test_people_on_another_instance_use_a_live_app(
    people: tuple[Person, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob, carol = people
    ref, files = await garden(alice)

    page = await alice.share(ref, bob.handle, allow_comments=True, allow_actions=True)
    [grant] = page["remote"]
    assert (grant["person"]["handle"], grant["capabilities"]) == (bob.handle, ["act", "comment"])
    waiting = await bob.receive(grant["grant_id"], accept=False)
    refused = await bob.call("GET", bob.document(waiting, "source"))
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "not_accepted")
    item = await bob.receive(grant["grant_id"])
    # Somebody else's item is nobody's business.
    assert (await carol.call("GET", carol.document(item, "source"))).status_code == 404

    # Reading.
    answer = await bob.call("GET", bob.document(item, "source"))
    assert "no-store" in answer.headers["cache-control"]
    source = answer.json()
    assert (source["format"], source["title"], source["content_ref"]) == ("rich", "Garden", ref)
    definition = await bob.ask("GET", bob.document(item, "definition"))
    assert definition["rich_payload"] == source["rich_payload"]
    assert PROMPT not in str(source)
    assert (await bob.ask("GET", bob.document(item, "details")))["can_view_source"] is False
    evaluated = await bob.ask(
        "GET", bob.document(item, "data"), params={"params": '{"bed":"South"}'}
    )
    assert {block["status"] for block in evaluated["blocks"].values()} == {"fresh"}, evaluated
    tables = [block["fields"].get("rows") for block in evaluated["blocks"].values()]
    assert [{"crop": "Kale"}] in tables
    [media_key] = source["rich_payload"]["media_manifest"]
    for part, content, kind in (
        (f"media/{media_key}", png(), "image/png"),
        ("map-tiles/1/0/1.png", TILE, "image/png"),
        (f"custom-assets/{files['logo']}", png("navy"), "image/png"),
    ):
        shown = await bob.call("GET", bob.document(item, part))
        assert (shown.status_code, shown.content) == (200, content), part
        assert shown.headers["content-type"] == kind
        assert shown.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert shown.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in shown.headers["cache-control"]
    view = await bob.ask("GET", bob.document(item, f"custom-sources/{files['view']}"))
    assert view["source"] == "<p>A view</p>"
    # Only what the document declares, not everything that its owner has.
    assert (
        await bob.call("GET", bob.document(item, f"custom-assets/{files['photo']}"))
    ).status_code == 404
    exported = await bob.call(
        "GET", bob.document(item, "source/download"), params={"format": "html"}
    )
    assert exported.headers["content-disposition"] == "attachment; filename*=UTF-8''Garden.html"
    assert exported.headers["content-type"] == "application/octet-stream"

    # Comments. The owner's name is public, their email is not.
    resolved = await bob.ask("GET", bob.document(item, "sources/resolve"))
    assert (resolved["capabilities"]["comment"], resolved["capabilities"]["moderate"]) == (
        True,
        False,
    )
    asked = comment(resolved, "Is this *kale*?")
    thread = await bob.ask("POST", bob.document(item, "threads"), json=asked)
    assert (await bob.ask("POST", bob.document(item, "threads"), json=asked))["thread_id"] == (
        thread["thread_id"]
    )
    owned = await alice.ask("GET", f"/feedback/subjects/{resolved['subject_id']}/threads")
    [seen] = owned["items"]
    author = seen["entries"][0]["author"]
    assert (author["label"], author["handle"], author["kind"]) == (
        "Bob Example",
        bob.handle,
        "federated_user",
    )
    await alice.ask(
        "POST",
        f"/feedback/threads/{thread['thread_id']}/entries",
        json={
            "creation_key": uuid4().hex,
            "expected_thread_version": seen["version"],
            "body": "Yes.",
            "context": {"kind": "standalone"},
        },
    )
    [mine] = (await bob.ask("GET", bob.document(item, "threads")))["items"]
    names = [entry["author"]["label"] for entry in mine["entries"]]
    assert names == ["Bob Example", "Alice Example"]
    assert alice.email not in str(mine)
    edited = await bob.ask(
        "PUT",
        bob.document(item, f"entries/{mine['entries'][0]['entry_id']}"),
        json={"expected_version": 1, "body": "Is this kale or chard?"},
    )
    assert edited["body"] == "Is this kale or chard?"

    # A second person has the same document, and takes part in the same discussion.
    shared = await alice.share(ref, carol.handle, allow_comments=True, allow_actions=True)
    [other] = [g for g in shared["remote"] if g["person"]["handle"] == carol.handle]
    hers = await carol.receive(other["grant_id"])
    [same] = (await carol.ask("GET", carol.document(hers, "threads")))["items"]
    assert [entry["author"]["is_self"] for entry in same["entries"]] == [False, False]
    assert same["entries"][0]["author"]["handle"] == bob.handle
    # What somebody else wrote is theirs to change.
    foreign = carol.document(hers, f"entries/{same['entries'][0]['entry_id']}")
    rewritten = {"expected_version": 2, "body": "Chard."}
    assert (await carol.call("PUT", foreign, json=rewritten)).status_code == 403

    # An action with a file. The answer of the first attempt is lost on its way.
    key = uuid4().hex
    query = {"deliverable_id": ref, "idempotency_key": key, "filename": "beans.png"}
    stored = await bob.ask(
        "POST",
        bob.document(item, "actions/harvest/uploads/photo"),
        params=query,
        content=png("green"),
        headers={"Content-Type": "image/png"},
    )
    wanted = {"idempotency_key": key, "inputs": {"grams": 250, "photo": [stored["artifact_id"]]}}
    send = FederationHttpClient.request

    async def lose_the_answer(
        self: Any, origin: Any, method: str, target: str, **options: Any
    ) -> Any:
        answer = await send(self, origin, method, target, **options)
        if "/runs?" in target:
            raise FederationUnreachableError
        return answer

    run_path, on_this = bob.document(item, "actions/harvest/runs"), {"deliverable_id": ref}
    with monkeypatch.context() as patched:
        patched.setattr(FederationHttpClient, "request", lose_the_answer)
        lost = await bob.call("POST", run_path, params=on_this, json=wanted)
    assert (lost.status_code, lost.json()["detail"]["code"]) == (503, "temporarily_unavailable")
    first = await bob.ask("POST", run_path, params=on_this, json=wanted)
    again = await bob.ask("POST", run_path, params=on_this, json=wanted)
    assert first["run_id"] == again["run_id"]
    assert await runs_of(alice) == 1
    assert (first["surface"], first["triggered_by"], first["task_id"]) == (
        "federated",
        bob.handle,
        None,
    )
    [listed] = (await bob.ask("GET", bob.document(item, "action-runs")))["items"]
    assert listed["run_id"] == first["run_id"]
    file = f"action-runs/{first['run_id']}/files/{stored['artifact_id']}"
    returned = await bob.call("GET", bob.document(item, file))
    assert (returned.content, returned.headers["content-disposition"]) == (
        png("green"),
        "attachment; filename*=UTF-8''beans.png",
    )
    assert (await carol.ask("GET", carol.document(hers, "action-runs")))["items"] == []
    for part in (f"action-runs/{first['run_id']}", file):
        assert (await carol.call("GET", carol.document(hers, part))).status_code == 404
    # The same key of another person is another run.
    carols = await carol.ask(
        "POST",
        carol.document(hers, "actions/harvest/runs"),
        params=on_this,
        json={"idempotency_key": key, "inputs": {"grams": 1}},
    )
    assert carols["run_id"] != first["run_id"]

    # A new revision is there at the next request, without anything being shared again.
    newer = await alice.publish(
        {"title": "Garden 2", "blocks": [{"type": "divider"}]}, supersedes=ref
    )
    assert (await bob.ask("GET", bob.document(item, "source")))["content_ref"] == newer
    # Their earlier comments stay theirs.
    assert len((await bob.ask("GET", bob.document(item, "threads")))["items"]) == 1

    # An account that may only read here cannot act there either.
    async with bob.home.app.state.session_factory() as session:
        await update_user(session, bob.email, role="viewer")
        await session.commit()
    resolved = await bob.ask("GET", bob.document(item, "sources/resolve"))
    assert resolved["capabilities"] == {
        name: name == "read"
        for name in ("read", "comment", "act", "moderate", "dispatch", "disclose")
    }
    denied = await bob.call("POST", bob.document(item, "threads"), json=comment(resolved, "Hm"))
    assert denied.status_code == 403


@both_databases
async def test_what_failed_is_tried_again_with_what_the_reader_entered(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, carol = people
    ref, _ = await garden(alice)
    documents = []
    for person in (bob, carol):
        page = await alice.share(ref, person.handle, allow_actions=True)
        [grant] = [g for g in page["remote"] if g["person"]["handle"] == person.handle]
        item = await person.receive(grant["grant_id"])
        documents.append(partial(person.document, item))
    document, hers = documents
    run_path, on_this = document("actions/harvest/runs"), {"deliverable_id": ref}
    photo = await bob.ask(
        "POST",
        document("actions/harvest/uploads/photo"),
        params={**on_this, "idempotency_key": "first", "filename": "beans.png"},
        content=png("green"),
        headers={"Content-Type": "image/png"},
    )
    entered = {"grams": 250, "photo": [photo["artifact_id"]]}
    failed = await bob.ask(
        "POST", run_path, params=on_this, json={"idempotency_key": "first", "inputs": entered}
    )
    async with alice.home.app.state.session_factory() as session:
        task = await session.get(
            Task, (await session.get(DeliverableActionRun, failed["run_id"])).task_id
        )
        task.status = "failed"
        session.add(
            StepRun(
                step_run_id="sr_failed",
                task_id=task.task_id,
                step_name="write",
                step_type="tool_call",
                agent_id=alice.agent_id,
                attempt_number=task.attempt_number,
                status="failed",
                runtime_info={"allow_side_effects": True, "dispatch_started": True},
            )
        )
        await session.commit()
    seen = await bob.ask("GET", document(f"action-runs/{failed['run_id']}"))
    assert (seen["status"], seen["can_retry"], seen["retried_by"]) == ("failed", True, None)

    again = {"idempotency_key": "tap", "retry_of": failed["run_id"]}
    # Nobody else can, and they hear nothing about the run.
    other = await carol.call("POST", hers("actions/harvest/runs"), params=on_this, json=again)
    assert other.status_code == 503 and await runs_of(alice) == 1
    # The question whether it may happen twice reaches the reader.
    asked = await bob.call("POST", run_path, params=on_this, json=again)
    refusal = asked.json()["detail"]
    assert (asked.status_code, refusal["code"]) == (409, "repeat_unconfirmed")
    assert refusal["message"] == "Part of this may already have been done. Run it again?"
    assert await runs_of(alice) == 1

    again["confirm_repeat"] = True
    new = await bob.ask("POST", run_path, params=on_this, json=again)
    assert (await bob.ask("POST", run_path, params=on_this, json=again))["run_id"] == new["run_id"]
    assert new["run_id"] != failed["run_id"] and await runs_of(alice) == 2
    assert (new["inputs"]["grams"], new["triggered_by"]) == (250, bob.handle)
    file = document(f"action-runs/{new['run_id']}/files/{photo['artifact_id']}")
    assert (await bob.call("GET", file)).content == png("green")
    seen = await bob.ask("GET", document(f"action-runs/{failed['run_id']}"))
    assert (seen["can_retry"], seen["retried_by"]) == (False, new["run_id"])


@both_databases
async def test_the_other_direction_and_the_recipients_agent(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, carol = people
    notes = await bob.publish_file(b"# Notes\n\nWater the beans.\n", "text/markdown", "notes.md")
    page = await bob.share(notes, alice.handle)
    item = await alice.receive(page["remote"][0]["grant_id"])
    source = await alice.ask("GET", alice.document(item, "source"))
    assert (source["mime_type"], source["content"]) == (
        "text/markdown",
        "# Notes\n\nWater the beans.\n",
    )
    saved = await alice.call("GET", alice.document(item, "source/download"))
    assert saved.headers["content-disposition"] == "attachment; filename*=UTF-8''notes.md"
    # Reading was all that bob allowed.
    resolved = await alice.ask("GET", alice.document(item, "sources/resolve"))
    assert resolved["capabilities"]["comment"] is False
    denied = await alice.call("POST", alice.document(item, "threads"), json=comment(resolved, "Hi"))
    assert (denied.status_code, denied.json()["detail"]["code"]) == (403, "feedback_forbidden")

    # Alice's agent reads it by its reference; carol's agent, on bob's instance, does not.
    fed = f"fed_{item}"
    read = await use_tool(alice, "artifact_read", artifact_id=fed)
    assert not read.is_error and "Water the beans." in read.output, read.output
    content = await use_tool(alice, "artifact_get_content", artifact_id=fed)
    assert bob.handle in content.output and "# Notes" in content.output
    ref, _ = await garden(bob)
    shared = await bob.share(ref, alice.handle)
    live = await alice.receive(shared["remote"][0]["grant_id"])
    exported = await use_tool(alice, "artifact_get_content", artifact_id=f"fed_{live}")
    assert "Garden" in exported.output and PROMPT not in exported.output, exported.output
    for stranger in (bob, carol):
        assert (await use_tool(stranger, "artifact_read", artifact_id=fed)).is_error
    await bob.share(notes, alice.handle, version=1, revoked=True)
    ended = await use_tool(alice, "artifact_read", artifact_id=fed)
    assert ended.is_error and "no longer shared" in ended.output


@both_databases
async def test_private_notes_on_items_stay_with_the_owners_instance(
    people: tuple[Person, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob, _carol = people
    notes = json.dumps([{"id": "n", "text": "Secret plan", "author": alice.email}])
    work = await alice.publish_file(
        json.dumps([{"title": "Roof", "notes": notes}]).encode(), "application/json", "work.json"
    )
    notes_block = {"list_column": "notes", "add": {"run": "note", "text_input": "text"}}
    ref = await alice.publish(
        {
            "title": "Work",
            "data_sources": {"work": {"artifact": work}},
            "actions": {
                "note": {
                    "label": "Note",
                    "inputs": {"text": {"type": "text", "max_length": 200}},
                    "workflow": {"steps": [{"name": "note", "type": "run", "prompt": PROMPT}]},
                }
            },
            "blocks": [
                {
                    "type": "data_table",
                    "layout": "items",
                    "row_key": "title",
                    "columns": [{"key": name, "label": name} for name in ("title", "notes")],
                    "rows": {"query": "select title, notes from work"},
                    "item": {"title_column": "title", "detail": {"notes": notes_block}},
                }
            ],
        }
    )
    assert "Secret plan" in str(await alice.ask("GET", f"/deliverables/{ref}/data"))

    sent = Sent(alice.home, monkeypatch)
    page = await alice.share(ref, bob.handle, allow_comments=True, allow_actions=True)
    item = await bob.receive(page["remote"][0]["grant_id"])
    assert "Roof" in str(await bob.ask("GET", bob.document(item, "data")))
    assert b"Roof" in sent.said
    assert b"Secret plan" not in sent.said
    assert alice.email.encode() not in sent.said


class Sent:
    """Everything that one instance answers to the others."""

    def __init__(self, owner: Application, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked: list[str] = []
        self.said = bytearray()
        request, listen = FederationHttpClient.request, FederationHttpClient.open_events
        read = FederationStream.read

        async def record(client: Any, origin: Any, method: str, target: str, **options: Any) -> Any:
            answer = await request(client, origin, method, target, **options)
            if origin == owner.origin:
                self.asked.append(target.partition("?")[0].rpartition("/documents/")[2])
                self.said += answer.body
            return answer

        async def record_stream(client: Any, origin: Any, target: str, **options: Any) -> Any:
            self.asked.append(target.rpartition("/documents/")[2])
            return await listen(client, origin, target, **options)

        async def record_part(stream: Any) -> bytes:
            part = await read(stream)
            self.said += part
            return part

        monkeypatch.setattr(FederationHttpClient, "request", record)
        monkeypatch.setattr(FederationHttpClient, "open_events", record_stream)
        monkeypatch.setattr(FederationStream, "read", record_part)

    def times(self, part: str) -> int:
        return sum(target.endswith(f"/{part}") for target in self.asked)


async def names(person: Person, item_or_ref: str) -> list[str]:
    """Read the people of the family tree as the viewer does after it heard of a change."""
    path = (
        person.document(item_or_ref, "data")
        if item_or_ref.startswith("fit_")
        else f"/deliverables/{item_or_ref}/data"
    )
    blocks = (await person.ask("GET", path))["blocks"].values()
    [rows] = [block["fields"]["rows"] for block in blocks if "rows" in block["fields"]]
    return [row["name"] for row in rows]


async def add_person(
    person: Person, item_or_ref: str, ref: str, name: str, born: int, *, executes: bool = True
) -> str:
    """Run the action of the family tree and, where runs are executed, wait for its end."""
    foreign = item_or_ref.startswith("fit_")
    path, params = (
        (person.document(item_or_ref, "actions/add_person/runs"), {"deliverable_id": ref})
        if foreign
        else (f"/deliverables/{ref}/actions/add_person/runs", {})
    )
    inputs = {"name": name, "born": born}
    wanted = {"idempotency_key": uuid4().hex, "inputs": inputs}
    run_id: str = (await person.ask("POST", path, params=params, json=wanted))["run_id"]
    if not executes:
        return run_id
    own = f"action-runs/{run_id}"
    status = person.document(item_or_ref, own) if foreign else f"/deliverables/{ref}/{own}"
    async with asyncio.timeout(60):
        while (run := await person.ask("GET", status))["completed_at"] is None:
            await asyncio.sleep(0.1)
    assert run["status"] == "completed", str(run)
    return run_id


def reply(thread: dict[str, Any], body: str, **more: Any) -> dict[str, Any]:
    return {
        "creation_key": uuid4().hex,
        "expected_thread_version": thread["version"],
        "body": body,
        **more,
    }


@both_databases
async def test_a_family_on_two_instances_uses_one_app(
    world: World,
    people: tuple[Person, Person, Person],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alice shares her family tree with dora, who is here, and bob and carol, who are not."""
    alice, bob, carol = people
    dora = await Person(alice.home, "dora").move_in()
    sent = Sent(alice.home, monkeypatch)
    ref, _ = await family_tree(alice)
    may = {"allow_comments": True, "allow_actions": True}
    await alice.share(ref, dora.email, **may)
    items = {}
    for person in (bob, carol):
        page = await alice.share(ref, person.handle, **may)
        [grant] = [g for g in page["remote"] if g["person"]["handle"] == person.handle]
        items[person] = await person.receive(grant["grant_id"])
    here, there = items[bob], items[carol]

    async with (
        alice.opens(ref) as alices,
        dora.opens(ref) as doras,
        bob.opens(here) as bobs,
        bob.opens(here) as bobs_phone,
        carol.opens(there) as carols,
    ):
        everybody = {alices: alice, doras: dora, bobs: bob, bobs_phone: bob, carols: carol}

        async def see(expected: list[str], windows: dict[Window, Person]) -> None:
            """Everybody is told, and then reads what is there now. Nobody reloads."""
            for window, person in windows.items():
                while await names(person, items.get(person, ref)) != expected:
                    await window.hears()

        # What a page reads when it opens. It says that there is a chat, not how it works; what
        # the owner's instance said is checked at the end.
        for part in ("source", "definition"):
            shown = (await bob.ask("GET", bob.document(here, part)))["rich_payload"]
            assert shown["title"] == "Family tree"
            assert not {"greeting", "instructions", "actions"} & shown["chat"].keys()
        # Each hears first what is current. Bob has one stream for his two windows.
        for window in everybody:
            await window.hears()
        assert sent.times("events") == 2

        # Somebody on the other instance adds a person, then the owner does.
        run = await add_person(bob, here, ref, "Clara", 1984)
        await see(["Agnes", "Bruno", "Clara"], everybody)
        await add_person(alice, ref, ref, "Dita", 1990)
        await see(["Agnes", "Bruno", "Clara", "Dita"], everybody)
        # Whose run it was stays between bob and the owner.
        [bobs_run] = (await bob.ask("GET", bob.document(here, "action-runs")))["items"]
        assert (bobs_run["run_id"], bobs_run["status"]) == (run, "completed")
        assert (await carol.ask("GET", carol.document(there, "action-runs")))["items"] == []

        async def hear_of_comments() -> None:
            """Everybody is told that there is something new to read, and nobody what it is."""
            for window in everybody:
                news = await window.hears(lambda event: event["comments_changed"])
                assert "Agnes" not in str(news)

        # One discussion, in which everybody is known by name.
        resolved = await bob.ask("GET", bob.document(here, "sources/resolve"))
        asked = comment(resolved, "Who is Bruno's mother?")
        await bob.ask("POST", bob.document(here, "threads"), json=asked)
        await hear_of_comments()
        [thread] = (await carol.ask("GET", carol.document(there, "threads")))["items"]
        answers = carol.document(there, f"threads/{thread['thread_id']}/entries")
        await carol.ask("POST", answers, json=reply(thread, "Agnes."))
        await hear_of_comments()
        [thread] = (await bob.ask("GET", bob.document(here, "threads")))["items"]
        local = f"/feedback/threads/{thread['thread_id']}"
        standalone = {"context": {"kind": "standalone"}}
        await dora.ask("POST", f"{local}/entries", json=reply(thread, "Yes, Agnes.", **standalone))
        await hear_of_comments()
        for person, path, doras_name in (
            # People on one instance know each other by their accounts, and nobody else does.
            (alice, local, dora.email),
            (bob, bob.document(here, f"threads/{thread['thread_id']}"), "Dora Example"),
            (carol, carol.document(there, f"threads/{thread['thread_id']}"), "Dora Example"),
        ):
            entries = (await person.ask("GET", path))["entries"]
            assert [
                (entry["author"]["label"], entry["author"].get("handle"), entry["body"])
                for entry in entries
            ] == [
                ("Bob Example", bob.handle, "Who is Bruno's mother?"),
                ("Carol Example", carol.handle, "Agnes."),
                (doras_name, None, "Yes, Agnes."),
            ]
        # Only who started it, and the owner, resolve it.
        resolution = {"expected_version": 3, "state": "resolved", "reason": ""}
        part = f"threads/{thread['thread_id']}/resolution"
        refused = await carol.call("POST", carol.document(there, part), json=resolution)
        assert refused.status_code == 403, refused.text
        done = await bob.ask("POST", bob.document(here, part), json=resolution)
        assert done["state"] == "resolved"
        await hear_of_comments()

        # Bob asks the chat to add somebody. Its agent acts for him, under the hard profile.
        def answer(request: Any) -> list[dict[str, Any]]:
            if request.tool_results:
                return [say("I added Emil.")]
            inputs = {"name": "Emil", "born": 2020}
            return [call("document_action_run", action="add_person", inputs=inputs)]

        world.model.answer = answer
        empty = await bob.ask("GET", bob.document(here, "chat"))
        assert (empty["can_chat"], empty["greeting"], empty["items"]) == (True, GREETING, [])
        message = {"content": "Please add Emil, born in 2020.", "client_message_id": "m-1"}
        say_it = bob.document(here, "chat/messages")
        # The same message three times, twice at once: its sender does not know if it arrived.
        send = partial(bob.ask, "POST", say_it, params={"deliverable_id": ref}, json=message)
        await asyncio.gather(send(), send())
        await send()

        async def answered() -> bool:
            state = await bob.ask("GET", bob.document(here, "chat"))
            return not state["pending"] and any(i["role"] == "assistant" for i in state["items"])

        await eventually(answered)
        family = ["Agnes", "Bruno", "Clara", "Dita", "Emil"]
        await see(family, everybody)
        said = [
            (item["role"], item["content"])
            for item in (await bob.ask("GET", bob.document(here, "chat")))["items"]
            if item["kind"] == "message"
        ]
        assert said == [("user", message["content"]), ("assistant", "I added Emil.")]
        # It is his chat, not the one of the others.
        assert (await carol.ask("GET", carol.document(there, "chat")))["items"] == []
        [first, second] = world.model.requests
        assert INSTRUCTIONS in first.text and first.tools == second.tools
        assert first.tools <= {
            "get_current_datetime",
            "document_read",
            "document_action_run",
            "document_revise",
        }
        # Nobody's memories were read or written: Mnemory was only asked whether it is there.
        assert {path for path, _, _ in world.mnemory.requests} <= {"/health"}

        # The owner removes carol while everybody has it open.
        await alice.share(ref, carol.handle, 1, revoked=True)
        while not (await carols.hears())["unavailable"]:
            pass
        gone = await carol.call("GET", carol.document(there, "data"))
        assert (gone.status_code, gone.json()["detail"]["code"]) == (410, "no_longer_shared")
        await add_person(alice, ref, ref, "Oliver", 2024)
        await see([*family, "Oliver"], {w: p for w, p in everybody.items() if p is not carol})
        assert carols.heard == []

    # What alice's instance told the other one all the time.
    async with alice.home.app.state.session_factory() as session:
        ids = [
            value
            for column in (
                Conversation.conversation_id,
                Session.session_id,
                Session.intaris_session_id,
                DirectTurnRequestRow.request_id,
                DirectTurnRequestRow.turn_id,
                Task.task_id,
                Agent.agent_id,
            )
            for value in await session.scalars(select(column))
            if value
        ]
    assert len(ids) > 6
    secrets = [alice.email, dora.email, INSTRUCTIONS, *ids]
    assert [secret for secret in secrets if secret.encode() in sent.said] == []


async def listen(person: Person, owner: Person, grant_id: str) -> FederationStream:
    """Open a stream at the owner's instance, whatever the person's own instance believes."""
    client = person.home.federation.runtime.client
    stream: FederationStream = await client.open_events(
        owner.home.origin,
        f"/federation/v1/documents/{grant_id}/events",
        max_response_bytes=1024**2,
        subject=parse_handle(person.handle),
        silence=30,
    )
    return stream


@both_databases
async def test_an_open_stream_ends_with_the_access(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    a, b = alice.home, bob.home
    events = a.app.state.federated_document_events

    async def trash(ref: str) -> None:
        path = f"/library/items/deliverable/{ref}"
        impact = await alice.ask("GET", f"{path}/deletion-impact")
        await alice.ask("POST", f"{path}/trash", json={"impact_digest": impact["impact_digest"]})

    async def account(change: Callable[..., Awaitable[Any]], *arguments: Any) -> None:
        async with a.app.state.session_factory() as session:
            await change(session, alice.email, *arguments)
            await session.commit()

    async def nothing(_: str) -> None:
        return None

    async def revoke(ref: str) -> None:
        await alice.share(ref, bob.handle, 1, revoked=True)

    async def revoke_and_change(ref: str) -> None:
        await revoke(ref)
        # A change that comes right after it is not told any more.
        await alice.publish({"title": "Newer", "blocks": []}, supersedes=ref)

    # How it ends, how that is taken back, and whether the stream is told or has to ask.
    ways: list[tuple[str, Callable[[str], Awaitable[Any]], Callable[[str], Any], bool]] = [
        ("revoked", revoke, nothing, True),
        ("revoked and changed", revoke_and_change, nothing, True),
        ("trashed", trash, nothing, True),
        (
            "off",
            lambda _: a.manage("set_mode", mode="off"),
            lambda _: a.manage("set_mode", mode="open"),
            False,
        ),
        (
            "blocked",
            lambda _: a.manage("block", origin=b.origin),
            lambda _: a.manage("unblock", origin=b.origin),
            False,
        ),
        (
            "disabled",
            lambda _: account(disable_user, ADMIN),
            lambda _: account(enable_user),
            False,
        ),
    ]
    for name, end, resume, told in ways:
        # Who is told does not wait for the next look.
        events.limits = StreamLimits(check_seconds=60 if told else 0.5, pause_seconds=0)
        ref, _ = await family_tree(alice)
        page = await alice.share(ref, bob.handle)
        stream = await listen(bob, alice, page["remote"][0]["grant_id"])
        try:
            assert (stream.status, b"data:" in await stream.read()) == (200, True), name
            await end(ref)
            rest = b""
            async with asyncio.timeout(15):
                while part := await stream.read():
                    rest += part
            assert b"data:" not in rest, name
        finally:
            await stream.aclose()
            await resume(ref)


@pytest.mark.parametrize("backend", ["sqlite"])
@pytest.mark.parametrize(
    ("end", "blocked"),
    [
        ("revoke", "http.response.start"),
        ("revoke", "http.response.body"),
        ("off", "http.response.start"),
        ("off", "http.response.body"),
        # Still a reader, but news about actions is only for those who may act.
        ("act", "http.response.body"),
    ],
)
async def test_what_waits_for_a_slow_connection_does_not_leave_after_the_access(
    people: tuple[Person, Person, Person], end: str, blocked: str
) -> None:
    alice, bob, _ = people
    state = alice.home.app.state
    ref, _ = await family_tree(alice)
    page = await alice.share(ref, bob.handle, allow_actions=end == "act")
    grant_id = page["remote"][0]["grant_id"]
    async with state.session_factory() as session:
        grant = await session.get(FederationGrantRow, grant_id)
    actor = Actor.federated(principal_id=grant.principal_id, handle=bob.handle, grant_id=grant_id)
    # Of a revoke the stream is told. For everything else it asks.
    state.federated_document_events.limits = StreamLimits(
        check_seconds=60 if end == "revoke" else 0.3
    )
    stream = await state.federated_document_events.open(actor, bob.home.origin, ref)
    if end == "act":
        await stream.tell({"head_id": ref, "heads": {}, "action_runs_changed": True})
    waiting, sent = asyncio.Event(), []

    async def send(message: Any) -> None:
        if message["type"] == blocked and not waiting.is_set():
            waiting.set()
            # The other side takes nothing now, and would take it later.
            await asyncio.sleep(10)
        sent.append(message)

    async def receive() -> Any:
        await asyncio.Event().wait()

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}}
    answering = asyncio.create_task(
        HeldStreamResponse(stream, stream.parts(), stream.close)(scope, receive, send)
    )
    await waiting.wait()
    if end == "revoke":
        await alice.share(ref, bob.handle, 1, revoked=True)
    elif end == "act":
        await alice.share(ref, bob.handle, 1, allow_actions=False)
    else:
        await alice.home.manage("set_mode", mode="off")
    async with asyncio.timeout(5):
        await answering
    assert [message for message in sent if message.get("body")] == []
    assert len(sent) == (blocked == "http.response.body")
    # Its place is free again.
    assert state.federated_document_events._places.held == set()


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_who_may_only_read_does_not_hear_what_others_do(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    alice.home.app.state.federated_document_events.limits = StreamLimits(
        check_seconds=0.5, pause_seconds=0
    )
    ref, _ = await family_tree(alice)
    page = await alice.share(ref, bob.handle)
    stream = await listen(bob, alice, page["remote"][0]["grant_id"])
    try:
        assert b"data:" in await stream.read()
        # Runs are only recorded here, so this one changes nothing that bob may see. Nor may he
        # see the discussions.
        await add_person(alice, ref, ref, "Clara", 1984, executes=False)
        context = {"kind": "standalone"}
        about = {"source": {"kind": "document", "content_ref": ref}, "context": context}
        resolved = await alice.ask("POST", "/feedback/sources/resolve", json=about)
        said = {**comment(resolved, "Who is missing?"), "context": context, "audience": "internal"}
        await alice.ask("POST", "/feedback/threads", json=said)
        rest = b"".join([await stream.read() for _ in range(4)])
        assert rest and b"data:" not in rest
    finally:
        await stream.aclose()


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_comment_costs_nothing_for_who_may_not_read_it(
    people: tuple[Person, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob, carol = people
    events = alice.home.app.state.federated_document_events
    events.limits = StreamLimits(check_seconds=60, pause_seconds=0)
    ref, _ = await family_tree(alice)
    asked: list[str] = []
    capabilities = events.capabilities

    async def counted(actor: Actor) -> frozenset[str] | None:
        asked.append(actor.label)
        return await capabilities(actor)

    streams = []
    try:
        for person, may in ((bob, False), (carol, True)):
            page = await alice.share(ref, person.handle, allow_comments=may)
            [grant] = [g for g in page["remote"] if g["person"]["handle"] == person.handle]
            streams.append(await listen(person, alice, grant["grant_id"]))
            assert b"data:" in await streams[-1].read()
        context = {"kind": "standalone"}
        about = {"source": {"kind": "document", "content_ref": ref}, "context": context}
        resolved = await alice.ask("POST", "/feedback/sources/resolve", json=about)
        monkeypatch.setattr(events, "capabilities", counted)
        for _ in range(3):
            said = {**comment(resolved, "Who is it?"), "context": context, "audience": "internal"}
            await alice.ask("POST", "/feedback/threads", json=said)
            assert b'"comments_changed":true' in await streams[1].read()
        assert len(asked) >= 3 and set(asked) == {carol.handle}
        # Who may read them from now on hears at the next question that there are some.
        await alice.share(ref, bob.handle, 1, allow_comments=True)
        [bobs] = [s for s in events._places.held if s.actor.label == bob.handle]
        bobs._news.set()
        assert b'"comments_changed":true' in await streams[0].read()
    finally:
        for stream in streams:
            await stream.aclose()


@both_databases
async def test_older_revisions_are_there_as_for_people_here(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    dora = await Person(alice.home, "dora").move_in()

    async def plan(text: str, supersedes: str | None = None) -> str:
        rich = {"title": "Plan", "blocks": [{"type": "markdown", "content": text}]}
        return await alice.publish(rich, supersedes=supersedes, text=text)

    first = await plan("Beans")
    second = await plan("Beans and kale", first)
    private = await plan("A diary")
    may = {"allow_comments": True}
    await alice.share(first, dora.email, **may)
    shared = await alice.share(first, bob.handle, **may)
    item = await bob.receive(shared["remote"][0]["grant_id"])
    regretted = await plan("Beans, kale and a diary", second)
    third = await plan("Beans, kale and peas", regretted)

    async def history() -> list[dict[str, Any]]:
        """Both have the same one."""
        hers = (await dora.ask("GET", f"/deliverables/{third}/revisions"))["revisions"]
        his: list[dict[str, Any]] = (await bob.ask("GET", bob.document(item, "revisions")))["items"]
        assert [(r["deliverable_id"], r["revision"], r["is_latest"]) for r in hers] == [
            (r["content_ref"], r["revision"], r["is_latest"]) for r in his
        ]
        return his

    def at(revision: str) -> dict[str, Any]:
        return {"params": {"revision": revision}}

    listed = await history()
    assert [r["content_ref"] for r in listed] == [third, regretted, second, first]
    # Agents are known by their name, and people by the one that they chose. Nobody by an ID.
    assert {revision["author"] for revision in listed} == {"Helper"}
    assert alice.agent_id not in str(listed) and alice.email not in str(listed)
    # The browser shows the time in its own zone, so it has to know which one this is.
    made = [datetime.fromisoformat(revision["created_at"]) for revision in listed]
    assert all(abs((datetime.now(UTC) - at).total_seconds()) < 600 for at in made)
    source = bob.document(item, "source")
    for ref, number, text in (
        (first, 1, "Beans"),
        (second, 2, "Beans and kale"),
        (third, 4, "Beans, kale and peas"),
    ):
        shown = await bob.ask("GET", source, **at(ref))
        assert (shown["content_ref"], shown["revision"], shown["latest_revision"]) == (
            ref,
            number,
            4,
        )
        assert shown["is_latest"] is (ref == third)
        assert shown["rich_payload"]["blocks"][0]["content"] == text
        definition = await bob.ask("GET", bob.document(item, "definition"), **at(ref))
        assert definition["deliverable_id"] == ref
        exported = await bob.call(
            "GET",
            bob.document(item, "source/download"),
            params={"format": "markdown", "revision": ref},
        )
        assert exported.text == text
    assert (await bob.ask("GET", source))["content_ref"] == third

    # A comment on an older revision belongs to that one, and everybody finds it on the newest.
    resolved = await bob.ask("GET", bob.document(item, "sources/resolve"), **at(first))
    assert resolved["source"]["content_ref"] == first
    threads = bob.document(item, "threads")
    await bob.ask("POST", threads, json=comment(resolved, "Only beans?"), **at(first))
    for ref in (first, third):
        [his] = (await bob.ask("GET", threads, **at(ref)))["items"]
        about = {"source": {"kind": "document", "content_ref": ref}}
        about["context"] = {"kind": "standalone"}
        subject = (await dora.ask("POST", "/feedback/sources/resolve", json=about))["subject_id"]
        [hers] = (await dora.ask("GET", f"/feedback/subjects/{subject}/threads"))["items"]
        for seen in (his, hers):
            assert seen["anchor"]["source"]["content_ref"] == first
            assert seen["entries"][0]["body"] == "Only beans?"
        # On another revision both learn in the same way where it belongs there.
        assert his.get("placement") == hers.get("placement")
        assert ("placement" in his) is (ref == third)

    # Another document of the same owner is not a revision of this one, for any request. Not even
    # for those that need no revision, such as an answer in a discussion that the reader knows.
    async def refuses(revision: str) -> None:
        answers = f"threads/{his['thread_id']}/entries"
        for method, part in (
            *(("GET", part) for part in ("source", "revisions", "definition", "threads")),
            ("POST", answers),
        ):
            body = {"json": reply(his, "Kale.")} if method == "POST" else {}
            refused = await bob.call(method, bob.document(item, part), **body, **at(revision))
            code = refused.json()["detail"]["code"]
            assert (refused.status_code, code) == (404, "revision_not_found"), part

    for other in (private, f"dlv_{'0' * 32}", f"art_{'0' * 32}"):
        await refuses(other)
    assert (await bob.call("GET", source, **at("../x"))).status_code == 422
    # A revision that the owner removed is gone for both.
    path = f"/library/items/deliverable/{regretted}"
    scope = {"scope": "revision"}
    impact = await alice.ask("GET", f"{path}/deletion-impact", params=scope)
    digest = {"impact_digest": impact["impact_digest"]}
    await alice.ask("POST", f"{path}/trash", json={**scope, **digest})
    assert [revision["content_ref"] for revision in await history()] == [third, second, first]
    await refuses(regretted)
    [untouched] = (await bob.ask("GET", threads))["items"]
    assert len(untouched["entries"]) == 1

    # The history of a file.
    notes = await alice.publish_file(b"Beans", "text/markdown", "notes.md")
    page = await alice.share(notes, bob.handle)
    file = await bob.receive(page["remote"][0]["grant_id"])
    newer = {"filename": "notes.md", "mime_type": "text/markdown", "content": "Kale"}
    await alice.ask("POST", f"/library/artifacts/{notes}/revisions", json=newer)
    revisions = (await bob.ask("GET", bob.document(file, "revisions")))["items"]
    assert [(r["revision"], r["author"], r["is_latest"]) for r in revisions] == [
        (2, "Alice Example", True),
        (1, "Alice Example", False),
    ]
    for revision, text in zip(revisions, ("Kale", "Beans"), strict=True):
        shown = await bob.ask("GET", bob.document(file, "source"), **at(revision["content_ref"]))
        assert shown["content"] == text

    # All of it ends with the share.
    await alice.share(first, bob.handle, 1, revoked=True)
    for part in ("revisions", "source", "definition", "threads", "source/download"):
        ended = await bob.call("GET", bob.document(item, part), **at(first))
        assert (ended.status_code, ended.json()["detail"]["code"]) == (410, "no_longer_shared"), (
            part
        )


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_file_opens_wherever_it_came_from(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _carol = people
    # What somebody attached in a chat, a generated PDF, and a generated picture.
    for prefix in ("att", "doc", "img"):
        file = await alice.publish_file(b"Beans", "text/markdown", "notes.md", prefix=prefix)
        page = await alice.share(file, bob.handle, allow_comments=True)
        item = await bob.receive(page["remote"][0]["grant_id"])
        assert (await bob.ask("GET", bob.document(item, "source")))["content"] == "Beans"
        [revision] = (await bob.ask("GET", bob.document(item, "revisions")))["items"]
        named = {"revision": revision["content_ref"]}
        resolved = await bob.ask("GET", bob.document(item, "sources/resolve"), params=named)
        assert resolved["capabilities"]["comment"] is True


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_readers_own_instance_stops_passing_events_on(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    alice.home.app.state.federated_document_events.limits = StreamLimits(pause_seconds=0)
    ref, _ = await family_tree(alice)
    item = await bob.receive((await alice.share(ref, bob.handle))["remote"][0]["grant_id"])

    async def the_owner_goes_on() -> None:
        await alice.publish({"title": "Newer", "blocks": []}, supersedes=ref)

    async def another_replica_heard_of_a_change() -> None:
        bob.home.app.state.shared_document_watches.changed_elsewhere(
            item, f"changed:{ref}:{'0' * 32}"
        )

    for goes_on in (another_replica_heard_of_a_change, the_owner_goes_on):
        async with bob.opens(item) as window:
            await window.hears()
            # The owner's instance does not know about this.
            await bob.home.manage("block", origin=alice.home.origin)
            await goes_on()
            news = await window.hears()
            assert (news["unavailable"], news["head_id"], news["heads"]) == (True, None, {})
        await bob.home.manage("unblock", origin=alice.home.origin)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_recording_is_played_through_the_readers_instance(
    people: tuple[Person, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob, carol = people
    sent = Sent(alice.home, monkeypatch)
    ref = await alice.publish(
        {"title": "Tales", "blocks": [{"type": "markdown", "content": "Once upon a time."}]}
    )
    sound = b"ID3" + bytes(range(256)) * 40
    part = await alice.publish_file(sound, "audio/mpeg", "part.mp3")
    private = await alice.publish_file(sound, "audio/mpeg", "private.mp3")
    async with alice.home.app.state.session_factory() as session:
        # What somebody from outside asked for, and what alice made for herself.
        for job_id, key, sounds in (
            ("job_1", "public-audio:tales", part),
            ("job_2", "my-podcast", private),
        ):
            session.add(
                AudioJobRow(
                    job_id=job_id,
                    owner_email=alice.email,
                    deliverable_id=ref,
                    idempotency_key=key,
                    mode="narration",
                    target_minutes=0,
                    status="completed",
                    total_parts=1,
                    part_artifact_ids=[sounds],
                )
            )
        await session.commit()
    item = await bob.receive((await alice.share(ref, bob.handle))["remote"][0]["grant_id"])
    heard = await bob.ask("GET", bob.document(item, "audio"))
    assert (heard["supported"], heard["can_cancel"]) == (True, False)
    [job] = heard["jobs"]
    path = job["parts"][0]["audio_url"].removeprefix("/api/v1")
    assert path == bob.document(item, f"audio/job_1/parts/{part}")
    whole = await bob.call("GET", path)
    assert (whole.status_code, whole.content) == (200, sound)
    assert whole.headers["content-type"] == "audio/mpeg"
    assert "no-store" in whole.headers["cache-control"]
    # Safari asks for parts, and plays nothing without them.
    some = await bob.call("GET", path, headers={"Range": "bytes=2-9"})
    assert (some.status_code, some.content) == (206, sound[2:10])
    assert some.headers["content-range"] == f"bytes 2-9/{len(sound)}"
    last = await bob.call("GET", path, headers={"Range": "bytes=-5"})
    assert (last.status_code, last.content) == (206, sound[-5:])
    beyond = await bob.call("GET", path, headers={"Range": f"bytes={len(sound)}-"})
    assert beyond.status_code == 416
    # Only what belongs to the recording, and only for who has the document.
    for other in (
        path.replace(part, private),
        bob.document(item, "audio/job_2"),
        bob.document(item, f"audio/job_2/parts/{private}"),
    ):
        assert (await bob.call("GET", other)).status_code == 404, other
    assert (await carol.call("GET", path)).status_code == 404
    # Nobody here can put a recording of their own among those.
    for key in ("public-audio:mine", "Public-Audio:mine"):
        mine = {"content_ref": ref, "mode": "narration", "idempotency_key": key}
        refused = await alice.call("POST", "/audio/jobs", json=mine)
        assert refused.status_code == 422
        assert refused.json()["error"]["message"] == "This idempotency key is reserved"
    # The owner's instance gives no address that would work without asking it again.
    assert b"job_1" in sent.said and b"sig=" not in sent.said
    await alice.share(ref, bob.handle, 1, revoked=True)
    assert (await bob.call("GET", path)).status_code in {404, 410}


@both_databases
async def test_open_streams_are_limited_and_reading_goes_on(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    events = alice.home.app.state.federated_document_events
    events.limits = StreamLimits(per_person=1)
    grants, items = [], []
    for _ in range(2):
        ref, _ = await family_tree(alice)
        grants.append((await alice.share(ref, bob.handle))["remote"][0]["grant_id"])
        items.append(await bob.receive(grants[-1]))
    first = await listen(bob, alice, grants[0])
    second = await listen(bob, alice, grants[1])
    try:
        assert (first.status, second.status) == (200, 429)
        async with bob.opens(items[1]) as window:
            assert await names(bob, items[1]) == ["Agnes", "Bruno"]
            assert window.heard == []
        # Opening the same document again takes the place of the stream before.
        again = await listen(bob, alice, grants[0])
        assert again.status == 200
        await again.aclose()
        async with asyncio.timeout(15):
            while await first.read():
                pass
    finally:
        await first.aclose()
        await second.aclose()


@pytest.fixture
async def replicated(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Any,  # noqa: F811
    authority: Authority,  # noqa: F811
) -> AsyncIterator[tuple[Application, Application]]:
    """Both instances with two controllers that tell each other what changed, as in HA mode."""

    class Talking(ClusterSignalService):
        def __init__(self, **options: Any) -> None:
            super().__init__(**{**options, "enabled": True})

    monkeypatch.setattr(cluster_module, "ClusterSignalService", Talking)
    async with two_instances(
        "postgres", tmp_path, monkeypatch, authority, replicas=2
    ) as applications:
        yield applications


async def test_replicas_share_the_stream_of_a_document(
    replicated: tuple[Application, Application],
) -> None:
    a, b = replicated
    alice, bob = await Person(a, "alice").move_in(), await Person(b, "bob").move_in()
    streams: list[str] = []

    def serves(scope: Any) -> int:
        """One controller of the owner's instance has the streams, the other does the rest."""
        if scope["path"].endswith("/events") and "/documents/" in scope["path"]:
            streams.append(scope["path"])
            return 1
        return 0

    a.serves, b.serves = serves, by_header
    ref, _ = await family_tree(alice)
    page = await alice.share(ref, bob.handle, allow_actions=True)
    item = await bob.receive(page["remote"][0]["grant_id"])

    async def see(expected: list[str], window: Window, replica: str) -> None:
        async def current() -> bool:
            path = bob.document(item, "data")
            read = await bob.ask("GET", path, headers={REPLICA_HEADER: replica})
            blocks = [block["fields"].get("rows") for block in read["blocks"].values()]
            return [row["name"] for rows in blocks for row in rows or []] == expected

        while not await current():
            await window.hears()

    async with bob.opens(item, replica=1) as phone, bob.opens(item, replica=0) as laptop:
        await phone.hears()
        await add_person(alice, ref, ref, "Clara", 1984)
        await see(["Agnes", "Bruno", "Clara"], phone, "1")
        await see(["Agnes", "Bruno", "Clara"], laptop, "0")
        # A new revision has a name that every window needs to follow it.
        newer = await alice.publish({"title": "Tree", "blocks": []}, supersedes=ref)
        for window in (phone, laptop):
            await window.hears(lambda event: event["head_id"] == newer)
        assert len(streams) == 1
        await phone.close()
        # The controller that listened has no window any more, so the other one takes over.
        await eventually(lambda: len(streams) == 2)
        third = await alice.publish({"title": "Tree 3", "blocks": []}, supersedes=newer)
        await laptop.hears(lambda event: event["head_id"] == third)
        # The owner's other controller ends the share. The one with the stream is told.
        await alice.share(ref, bob.handle, 1, revoked=True)
        await laptop.hears(lambda event: event["unavailable"])
        assert len(streams) == 2


@both_databases
async def test_everything_that_ends_access_stops_the_next_request(
    people: tuple[Person, Person, Person],
) -> None:
    alice, bob, _ = people
    a, b = alice.home, bob.home

    async def shared() -> tuple[str, dict[str, Any], str, dict[str, str]]:
        ref, _ = await garden(alice)
        page = await alice.share(ref, bob.handle, allow_comments=True, allow_actions=True)
        [grant] = page["remote"]
        item = await bob.receive(grant["grant_id"])
        source = await bob.ask("GET", bob.document(item, "source"))
        run = await bob.ask(
            "POST",
            bob.document(item, "actions/harvest/runs"),
            params={"deliverable_id": ref},
            json={"idempotency_key": uuid4().hex, "inputs": {"grams": 5}},
        )
        parts = {
            "source": "source",
            "data": "data",
            "media": f"media/{next(iter(source['rich_payload']['media_manifest']))}",
            "threads": "threads",
            "run": f"action-runs/{run['run_id']}",
        }
        await reads(item, parts, dict.fromkeys(parts, 200))
        return ref, grant, item, parts

    async def reads(item: str, parts: dict[str, str], expected: dict[str, int]) -> None:
        got = {
            name: (await bob.call("GET", bob.document(item, part))).status_code
            for name, part in parts.items()
        }
        assert got == expected

    async def account(change: Callable[..., Awaitable[Any]], *arguments: Any) -> None:
        async with a.app.state.session_factory() as session:
            await change(session, alice.email, *arguments)
            await session.commit()

    ref, grant, item, parts = await shared()

    # A permission that is taken away also ends reading what it brought.
    await alice.share(ref, grant["person"]["target_ref"], 1, allow_comments=True)
    await reads(item, parts, {**dict.fromkeys(parts, 200), "run": 403})
    fix = bob.document(item, f"{parts['run']}/fix")
    assert (await bob.call("POST", fix, json={"body": "It failed."})).status_code == 403
    await alice.share(ref, bob.handle, 2, allow_actions=True)
    await reads(item, parts, {**dict.fromkeys(parts, 200), "threads": 403})
    await alice.share(ref, bob.handle, 3, allow_comments=True, allow_actions=True)

    # What can come back is only unavailable, on either side's switch.
    gone = dict.fromkeys(parts, 503)
    there = {**gone, "media": 404, "run": 404}
    for stop, expected, resume in (
        (a.manage("set_mode", mode="off"), there, a.manage("set_mode", mode="open")),
        (a.manage("block", origin=b.origin), gone, a.manage("unblock", origin=b.origin)),
        (b.manage("set_mode", mode="off"), gone, b.manage("set_mode", mode="open")),
        (b.manage("block", origin=a.origin), gone, b.manage("unblock", origin=a.origin)),
        (account(disable_user, ADMIN), there, account(enable_user)),
    ):
        await stop
        await reads(item, parts, expected)
        await resume
        await reads(item, parts, dict.fromkeys(parts, 200))

    # What the owner ends is over at once, and the person is told so.
    async def ended_for(item_id: str, names: dict[str, str]) -> None:
        # The first answer already knows it, whether or not the notice arrived yet.
        first = await bob.call("GET", bob.document(item_id, names["source"]))
        assert (first.status_code, first.json()["detail"]["code"]) == (410, "no_longer_shared")
        await reads(item_id, names, dict.fromkeys(names, 410))

    await alice.share(ref, bob.handle, 4, revoked=True)
    # Also when a picture is what is asked for first.
    assert (await bob.call("GET", bob.document(item, parts["media"]))).status_code in {404, 410}
    await ended_for(item, parts)

    ref, _, item, parts = await shared()
    impact = await alice.ask("GET", f"/library/items/deliverable/{ref}/deletion-impact")
    trashed = await alice.call(
        "POST",
        f"/library/items/deliverable/{ref}/trash",
        json={"impact_digest": impact["impact_digest"]},
    )
    assert trashed.status_code == 201, trashed.text
    await ended_for(item, parts)

    # The person themselves declines, and then blocks whoever sends the next one.
    ref, grant, item, parts = await shared()
    await bob.ask("POST", f"/federation/items/{item}/decline")
    await ended_for(item, parts)

    async def refused_there() -> bool:
        # Whatever bob's instance believes, the owner's does not serve it any more.
        answer = await b.federation.runtime.client.request(
            a.origin,
            "GET",
            f"/federation/v1/documents/{grant['grant_id']}/source",
            subject=parse_handle(bob.handle),
            max_response_bytes=1024**2,
        )
        return answer.status == 404

    await eventually(refused_there)
    ref, grant, item, parts = await shared()
    await bob.ask("POST", "/federation/blocks", json={"target": alice.handle})
    await ended_for(item, parts)

    async def declined() -> bool:
        listed = await alice.ask("GET", f"/library/items/deliverable/{ref}/people")
        return [entry["status"] for entry in listed["remote"]] == ["declined"]

    await eventually(declined)
