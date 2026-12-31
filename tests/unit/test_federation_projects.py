"""A person on another instance takes part in a project (docs/specs/08-federation.md §12)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import update

from cognis.core.agent_loop import _task_row_to_model
from cognis.core.federation import project_reads, shared_projects
from cognis.core.federation.identity import parse_handle
from cognis.core.federation.project_reads import ProjectState
from cognis.core.federation.streams import StreamLimits
from cognis.core.federation.transport import FederationStream
from cognis.core.project_task_delivery import fan_out_project_result
from cognis.store.models import DeliverableRow, Session, Task
from cognis.store.queries import disable_user, enable_user, list_conversation_sessions
from tests.unit.federation_documents_env import Person
from tests.unit.federation_projects_env import ANSWER, QUESTION, SECRET, Garden, Member
from tests.unit.scripted_services import Services
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import (
    ADMIN,
    Clock,
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
    instances,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> Services:
    scripted = Services()
    scripted.install(monkeypatch)
    return scripted


@pytest.fixture
async def people(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    services: Services,
    clock: Clock,  # noqa: F811
    authority: Authority,  # noqa: F811
) -> AsyncIterator[tuple[Garden, Person, Person]]:
    """Alice's project on one instance, bob on a second one, and carol on a third one."""
    async with instances(
        backend, tmp_path, monkeypatch, authority, a="alice", b="bob", c="carol"
    ) as homes:
        for home in homes:
            await home.allow_many_requests()
        a, b, c = homes
        alice, dora, bob, carol = [
            await Person(home, name).move_in()
            for home, name in ((a, "alice"), (a, "dora"), (b, "bob"), (c, "carol"))
        ]
        yield await Garden(alice, dora, services).plant(), bob, carol


def code(response: httpx.Response) -> str:
    answer = response.json()
    named: str = (answer.get("error") or answer["detail"])["code"]
    return named


async def join(garden: Garden, person: Person, role: str = "member") -> Member:
    """Add somebody from another instance, and let them accept."""
    grant_id = await garden.add(person, role)
    project_id = await person.receive(grant_id)
    return Member(person, garden, grant_id, project_id)


async def projects_of(person: Person) -> list[dict[str, Any]]:
    """The projects of other instances that somebody has in their list."""
    page = await person.ask("GET", "/federation/projects")
    assert page["next_cursor"] is None
    found: list[dict[str, Any]] = page["items"]
    return found


@both_databases
async def test_an_owner_adds_somebody_from_another_instance_like_somebody_here(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, _ = people
    alice, grants = garden.alice, f"/projects/{garden.project_id}/grants"

    refused = await alice.call(
        "POST", grants, json={"grantee_user_email": bob.handle, "permission": "manager"}
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "remote_manager_unsupported"
    assert "viewer or member" in refused.json()["error"]["message"]
    # Only the owner adds people, as for people here.
    refused = await garden.dora.call(
        "POST", grants, json={"grantee_user_email": bob.handle, "permission": "viewer"}
    )
    assert refused.status_code == 403

    grant_id = await garden.add(bob, "viewer")
    again = await alice.call(
        "POST", grants, json={"grantee_user_email": bob.handle, "permission": "viewer"}
    )
    assert again.status_code == 409
    # Everybody in the project sees that he is somewhere else.
    for person in (alice, garden.dora):
        [listed] = [
            grant
            for grant in await person.ask("GET", grants)
            if grant["grantee_type"] == "remote_person"
        ]
        assert (listed["permission"], listed["status"]) == ("viewer", "active")
        assert listed["person"]["handle"] == bob.handle
        assert listed["person"]["instance"] == bob.home.origin.removeprefix("https://")
        assert listed["grantee_user_email"] is None

    # He finds it where every other share waits, and it is no project of his until he accepts.
    item_id = await bob.receive(grant_id, accept=False)
    [item] = (await bob.ask("GET", "/federation/items"))["items"]
    assert (item["kind"], item["title"], item["status"]) == ("project", "Garden", "pending")
    assert await projects_of(bob) == []
    waiting = await bob.call("GET", f"/federation/projects/{item_id}")
    assert (waiting.status_code, code(waiting)) == (409, "not_accepted")
    await bob.ask("POST", f"/federation/items/{item_id}/accept")
    [project] = await projects_of(bob)
    assert (project["project_id"], project["name"], project["role"], project["available"]) == (
        item_id,
        "Garden",
        "viewer",
        True,
    )
    assert project["owner"]["handle"] == alice.handle
    assert project["instance"] == alice.home.origin.removeprefix("https://")

    # Leaving tells the owner, and she can add him again.
    await bob.ask("POST", f"/federation/projects/{item_id}/leave")
    assert await projects_of(bob) == []

    async def left() -> bool:
        entries = await alice.ask("GET", grants)
        return [e["status"] for e in entries if e["grant_id"] == grant_id] == ["declined"]

    await eventually(left)
    assert [grant["grant_id"] for grant in await garden.dora.ask("GET", grants)] != []
    assert all(grant["grantee_type"] == "user" for grant in await garden.dora.ask("GET", grants))
    assert await garden.add(bob) != grant_id


@both_databases
@pytest.mark.parametrize("role", ["viewer", "member"])
async def test_a_member_reads_what_is_shared_and_nothing_else(
    people: tuple[Garden, Person, Person], role: str
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob, role)

    project = await member.ask()
    assert (project["name"], project["description"], project["role"]) == (
        "Garden",
        "Beans and *kale*",
        role,
    )
    assert {(person["handle"], person["name"], person["role"]) for person in project["people"]} == {
        (garden.alice.handle, "Alice Example", "owner"),
        (garden.dora.handle, "Dora Example", "manager"),
        (bob.handle, "Bob Example", role),
    }

    documents = (await member.ask("/documents"))["items"]
    assert {document["title"] for document in documents} == {"Bed plan", "Result of Order seeds"}
    [plan] = [document for document in documents if document["title"] == "Bed plan"]
    assert plan["capabilities"] == ["act", "comment"]

    [chat] = (await member.ask("/chats"))["items"]
    assert (chat["title"], chat["author"]["handle"], chat["agent_name"], chat["has_unread"]) == (
        "Planting",
        garden.alice.handle,
        "Alice's gardener",
        True,
    )
    # Nothing is noted about a chat that he did not open, whether there is one or not.
    seen = {"last_message_at": chat["last_message_at"]}
    for unopened in (chat["chat_id"], f"conv_{'0' * 32}"):
        refused = await member.call("POST", f"/chats/{unopened}/read", json=seen)
        assert refused.status_code == 404, refused.text
    assert [item["has_unread"] for item in (await member.ask("/chats"))["items"]] == [True]
    view = await member.ask(f"/chats/{chat['chat_id']}")
    assert [(message["role"], message["content"]) for message in view["messages"]] == [
        ("user", QUESTION),
        ("assistant", ANSWER),
    ]
    assert view["older_cursor"] is None
    seen = {"last_message_at": view["chat"]["last_message_at"]}
    marked = await member.call("POST", f"/chats/{chat['chat_id']}/read", json=seen)
    assert marked.status_code == 200, marked.text
    assert [item["has_unread"] for item in (await member.ask("/chats"))["items"]] == [False]

    [task] = (await member.ask("/tasks"))["items"]
    assert (task["title"], task["status"], task["author"]["name"]) == (
        "Order seeds",
        "completed",
        "Alice Example",
    )
    shown = await member.ask(f"/tasks/{task['task_id']}")
    assert shown["task"]["summary"] == "Done: Order seeds"
    assert shown["description"] == "Do this: Order seeds"
    [result] = shown["documents"]
    assert result["title"] == "Result of Order seeds"

    # Documents open like one that was shared alone.
    for document in (plan, result):
        item = await bob.ask("GET", f"/federation/items/{document['item_id']}")
        assert (item["kind"], item["title"]) == ("document", document["title"])
        source = await bob.ask("GET", bob.document(document["item_id"], "source"))
        assert f"About {document['title']}" in json.dumps(source["rich_payload"])
    resolved = await bob.ask("GET", bob.document(plan["item_id"], "sources/resolve"))
    assert resolved["capabilities"]["comment"] is True
    # What he decides about them for himself stays with him.
    path = f"/federation/items/{plan['item_id']}"
    choice = {"starred": True, "custom_views_allowed": True}
    await bob.ask("PATCH", path, json=choice)
    assert choice.items() <= (await bob.ask("GET", path)).items()
    params = {"starred": True, "kind": "document", "query": "bed"}
    starred = (await bob.ask("GET", "/federation/items", params=params))["items"]
    assert [(item["item_id"], item["title"]) for item in starred] == [(plan["item_id"], "Bed plan")]
    await bob.ask("PATCH", path, json={"starred": False})
    assert (await bob.ask("GET", "/federation/items", params=params))["items"] == []
    assert (await bob.ask("GET", path))["custom_views_allowed"] is True


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_what_somebody_attached_in_a_shared_chat_is_a_document(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, _ = people
    chat = garden.shared["chat"]
    await garden.alice.publish_file(
        b"Beans", "text/plain", "beds.txt", prefix="att", uploaded_to=chat
    )
    member = await join(garden, bob)
    documents = {item["title"]: item for item in (await member.ask("/documents"))["items"]}
    assert set(documents) == {"Bed plan", "Result of Order seeds", "beds.txt"}
    item = documents["beds.txt"]["item_id"]
    assert (await bob.ask("GET", bob.document(item, "source")))["content"] == "Beans"


@both_databases
async def test_what_is_private_never_leaves(people: tuple[Garden, Person, Person]) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    # A file in a shared chat that is not in the project any more.
    intaris = garden.services.intaris
    [question] = [
        event
        for session_id in intaris.sessions
        for event in intaris.of_type(session_id, "user_message")
        if event["data"].get("content") == QUESTION
    ]
    question["data"]["attachments"] = [
        {
            "artifact_id": f"att_{'0' * 32}",
            "filename": f"{SECRET} letter.pdf",
            "kind": "pdf",
            "mime_type": "application/pdf",
            "size_bytes": 10,
        }
    ]
    asked = (await member.ask(f"/chats/{garden.shared['chat']}"))["messages"][0]
    assert asked["files"] == [{"item_id": None, "title": "Document"}]
    # Some of it exists only since a turn really ran.
    events = json.dumps(intaris.events)
    assert f"{SECRET} thought" in events and f"{SECRET} argument" in events

    everything = await member.everything()
    assert ANSWER in everything and "Bed plan" in everything and "Order seeds" in everything
    assert SECRET not in everything
    for secret in ("@example.com", "get_current_datetime", "cron", "sch_garden", "step_"):
        assert secret not in everything, secret
    # Neither what is listed on the member's side, nor the metadata of the share.
    listed = json.dumps([await bob.ask("GET", "/federation/items"), await member.ask()])
    metadata = await member.send(f"resources/grant/{member.grant_id}")
    assert SECRET not in listed + metadata.body.decode()


@both_databases
async def test_ids_of_anything_else_answer_like_ones_that_do_not_exist(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob)
    unknown = {
        "chat": "conv_00000000000000000000000000000000",
        "task": f"task_{'0' * 32}",
        "document": f"dlv_{'0' * 32}",
    }
    parts = {"chat": "chats", "task": "tasks", "document": "documents"}
    for kind, missing in unknown.items():
        path = f"projects/{member.grant_id}/{parts[kind]}"
        nothing = await member.send(f"{path}/{missing}")
        assert nothing.status == 404
        for name, hidden in garden.hidden.items():
            if name.endswith(kind):
                answer = await member.send(f"{path}/{hidden}")
                assert (answer.status, answer.body) == (nothing.status, nothing.body), name
        # The shared one is there, so the difference is the access and not the path.
        assert (await member.send(f"{path}/{garden.shared[kind]}")).status == 200

    # The same for everything about a document, by its own path.
    nothing = await member.send(f"documents/{member.grant_id}-{unknown['document']}/source")
    for name in ("own document", "other document", "app document"):
        reference = f"{member.grant_id}-{garden.hidden[name]}"
        for part in ("source", "definition", "sources/resolve", "events", "chat"):
            answer = await member.send(f"documents/{reference}/{part}")
            assert (answer.status, answer.body) == (nothing.status, nothing.body), (name, part)
    shared = f"documents/{member.grant_id}-{garden.shared['document']}/source"
    assert (await member.send(shared)).status == 200

    # A grant is its person's. Somebody else on the same instance or another one has nothing.
    erik = await Person(bob.home, "erik").move_in()
    for stranger in (erik, carol):
        assert await member.status(as_=stranger) == 404
        assert (await member.send(shared, as_=stranger)).status == 404
    # A grant for one document opens no project, and the grant of a project is no document.
    plan = await garden.alice.share(garden.shared["document"], carol.handle)
    [grant] = plan["remote"]
    single = Member(carol, garden, grant["grant_id"], "")
    assert await single.status() == 404
    reference = f"{grant['grant_id']}-{garden.shared['result']}"
    assert (await single.send(f"documents/{reference}/source")).status == 404
    assert (await member.send(f"documents/{member.grant_id}/source")).status == 404


@both_databases
async def test_every_change_of_access_holds_for_the_next_request(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob)
    other = await join(garden, carol, "viewer")
    chat, task = f"/chats/{garden.shared['chat']}", f"/tasks/{garden.shared['task']}"
    document = f"documents/{member.grant_id}-{garden.shared['document']}/source"

    # Visibility.
    assert await member.status(chat) == 200
    await garden.show(garden.shared["chat"], "private")
    assert await member.status(chat) == 404
    assert (await member.ask("/chats"))["items"] == []
    await garden.show(garden.shared["chat"], "project")
    assert await member.status(chat) == 200

    # Moving something out of the project.
    async def move(model: Any, item_id: str, project_id: str) -> None:
        async with garden.app.state.session_factory() as session:
            row = await session.get(model, item_id)
            row.project_id = project_id
            await session.commit()

    assert await member.status(task) == 200
    assert (await member.send(document)).status == 200
    for model, name in ((Task, "task"), (DeliverableRow, "document")):
        await move(model, garden.shared[name], garden.other_id)
    assert await member.status(task) == 404
    assert (await member.send(document)).status == 404
    for model, name in ((Task, "task"), (DeliverableRow, "document")):
        await move(model, garden.shared[name], garden.project_id)

    # The role.
    await garden.change_role(member.grant_id, "viewer")
    assert (await member.ask())["role"] == "viewer"

    async def told() -> bool:
        [listed] = await projects_of(bob)
        return bool(listed["role"] == "viewer")

    await eventually(told)

    # The owner's account, federation, and the project itself.
    async def account(change: Any, *arguments: Any) -> None:
        async with garden.app.state.session_factory() as session:
            await change(session, garden.alice.email, *arguments)
            await session.commit()

    a = garden.alice.home
    for stop, status, resume in (
        (a.manage("set_mode", mode="off"), 404, a.manage("set_mode", mode="open")),
        (
            a.manage("block", origin=bob.home.origin),
            401,
            a.manage("unblock", origin=bob.home.origin),
        ),
        (account(disable_user, ADMIN), 404, account(enable_user)),
    ):
        await stop
        assert await member.status() == status
        assert (await member.send(document)).status == status
        unavailable = await member.call("GET")
        assert unavailable.status_code == 503, unavailable.text
        # The list does not ask anybody, so it is there all the same.
        assert len(await projects_of(bob)) == 1
        await resume
        assert await member.status() == 200

    # Removing one member leaves the other one.
    await garden.remove(member.grant_id)
    assert await member.status() == 404
    assert (await member.send(document)).status == 404
    ended = await member.call("GET")
    assert (ended.status_code, code(ended)) == (410, "no_longer_shared")
    assert await projects_of(bob) == []
    assert await other.status() == 200
    await garden.alice.ask("DELETE", f"/projects/{garden.project_id}")
    assert await other.status() == 404

    async def gone() -> bool:
        return await projects_of(carol) == []

    await eventually(gone)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_long_lists_and_chats_come_in_pages(
    people: tuple[Garden, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    # Long results do not make the list of tasks too long to read.
    reports = [await garden.task(f"Report {number}", "project") for number in range(9)]
    async with garden.app.state.session_factory() as session:
        await session.execute(
            update(Task).where(Task.task_id.in_(reports)).values(result_summary="ž" * 1024 * 1024)
        )
        await session.commit()
    assert len((await member.ask("/tasks"))["items"]) == 10
    # The projects of a person come in pages too.
    grant = await garden.alice.ask(
        "POST",
        f"/projects/{garden.other_id}/grants",
        json={"grantee_user_email": bob.handle, "permission": "viewer"},
    )
    second = await bob.receive(grant["grant_id"])
    monkeypatch.setattr(shared_projects, "_MAX_LISTED", 1)
    first_page = await bob.ask("GET", "/federation/projects")
    rest = await bob.ask(
        "GET", "/federation/projects", params={"cursor": first_page["next_cursor"]}
    )
    assert rest["next_cursor"] is None
    assert [item["project_id"] for item in first_page["items"] + rest["items"]] == [
        second,
        member.project_id,
    ]
    for number in range(55):
        await garden.chat(garden.alice, f"Chat {number}", "project")
    titles: list[str] = []
    cursor = None
    pages = 0
    while pages == 0 or cursor:
        page = await member.ask("/chats", params={"cursor": cursor} if cursor else {})
        titles += [chat["title"] for chat in page["items"]]
        cursor, pages = page["next_cursor"], pages + 1
    assert pages == 2
    assert sorted(titles) == sorted(["Planting", *(f"Chat {number}" for number in range(55))])

    # A long chat was continued in a new session, which nobody notices who reads it.
    async with garden.app.state.session_factory() as session:
        [current] = await list_conversation_sessions(session, garden.shared["chat"], root_only=True)
        session.add(
            Session(
                session_id="sess_before",
                conversation_id=current.conversation_id,
                user_email=current.user_email,
                agent_id=current.agent_id,
                status="completed",
                started_at=current.started_at - timedelta(days=1),
            )
        )
        await session.commit()
    intaris = garden.services.intaris
    question = intaris.of_type(current.session_id, "user_message")[0]
    intaris.sessions["sess_before"] = intaris.sessions[current.session_id]
    intaris.events["sess_before"] = [
        {
            **question,
            "seq": number + 1,
            "data": {
                **question["data"],
                "content": f"Message {number}",
                "message_id": f"m{number}",
                "client_message_id": f"m{number}",
            },
        }
        for number in range(130)
    ]
    # The new session began with copies of the last messages, which are not said again.
    events = intaris.events[current.session_id]
    for copied in intaris.events["sess_before"][-3:]:
        data = {**copied["data"], "compaction_tail": True, "source_seq": copied["seq"]}
        events.append({**copied, "seq": len(events) + 1, "data": data})
    read: list[str] = []
    before = None
    pages = 0
    while pages == 0 or before:
        page = await member.ask(
            f"/chats/{garden.shared['chat']}", params={"before": before} if before else {}
        )
        read = [message["content"] for message in page["messages"]] + read
        before, pages = page["older_cursor"], pages + 1
    assert pages == 3
    assert read == [*(f"Message {number}" for number in range(130)), QUESTION, ANSWER]
    for bad in ("x", "1", "9.9.9"):
        answer = await member.send(
            f"projects/{member.grant_id}/chats/{garden.shared['chat']}?before={bad}"
        )
        assert answer.status == 422


# --- Live ---


async def listen(member: Member) -> FederationStream:
    """Open the stream of the project, whatever the member's own instance believes."""
    runtime = member.person.home.federation.runtime
    stream: FederationStream = await runtime.client.open_events(
        member.garden.alice.home.origin,
        f"/federation/v1/projects/{member.grant_id}/events",
        max_response_bytes=1024**2,
        subject=parse_handle(member.person.handle),
        silence=30,
    )
    assert stream.status == 200
    return stream


def names(*parts: str) -> Callable[[dict[str, Any]], bool]:
    return lambda event: set(parts) <= set(event["parts"])


@both_databases
async def test_an_open_project_hears_what_changed_and_nothing_about_the_rest(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    events = garden.app.state.federated_project_events
    # What happens here is told at once. Everything else shows at the next look.
    events.limits = StreamLimits(check_seconds=60, pause_seconds=0.2)
    async with bob.opens(member.project_id, project=True) as window:
        first = await window.hears()
        assert (first["type"], first["unavailable"]) == ("project_changed", False)
        assert set(first["parts"]) == {"project", "documents", "chats", "tasks"}

        await garden.say(garden.shared["chat"], "And the kale?")
        told = await window.hears(names("chats"))
        assert (told["chat_id"], told["task_id"]) == (garden.shared["chat"], None)
        view = await member.ask(f"/chats/{garden.shared['chat']}")
        assert "And the kale?" in [message["content"] for message in view["messages"]]

        new = await garden.document("Watering", garden.project_id)
        await window.hears(names("documents"))
        listed = (await member.ask("/documents"))["items"]
        assert new in [item["item_id"].partition("-")[2] for item in listed]

    async def closed() -> bool:
        return not events._places.held

    await eventually(closed)

    # What bob does not see moves nothing, not even the sign of life of the stream.
    looks = 0
    look = events.reads.state

    async def counted(*reader: Any) -> Any:
        nonlocal looks
        looks += 1
        return await look(*reader)

    stream = await listen(member)
    assert b"data:" in await stream.read()
    events.reads.state = counted
    more = asyncio.create_task(stream.read())
    try:
        await garden.say(garden.hidden["chat"], f"{SECRET} again")
        await garden.task(f"{SECRET} second", "private")
        await garden.say(garden.hidden["other chat"], f"{SECRET} there")
        await asyncio.wait({more}, timeout=1)
        assert looks > 0
        assert not more.done(), more.result()
        # The same stream still tells what he does see.
        await garden.say(garden.shared["chat"], "And the leeks?")
        async with asyncio.timeout(30):
            assert b"data:" in await more
    finally:
        more.cancel()
        await stream.aclose()


@both_databases
async def test_an_open_project_hears_what_becomes_private_far_down_the_list(
    people: tuple[Garden, Person, Person], monkeypatch: pytest.MonkeyPatch
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    # Only the newest chat is on the page that the stream reads, and there are others after it
    # before and after the change.
    await garden.chat(garden.alice, "Between", "project")
    newer = await garden.chat(garden.alice, "Newer", "project")
    monkeypatch.setattr(project_reads, "PAGE_SIZE", 1)
    events = garden.app.state.federated_project_events
    events.limits = StreamLimits(check_seconds=0.5, pause_seconds=0)
    async with bob.opens(member.project_id, project=True) as window:
        await window.hears()
        assert [chat["chat_id"] for chat in (await member.ask("/chats"))["items"]] == [newer]
        await garden.show(garden.shared["chat"], "private")
        told = await window.hears(names("chats"))
        # Bob's page reads whichever chat it has open.
        assert told["chat_id"] is None


def test_a_change_names_a_chat_only_when_none_is_gone() -> None:
    def state(chats: dict[str, str], total: int) -> ProjectState:
        listed = f"{sorted(chats.items())} {total}"
        return ProjectState(
            parts={"project": "p", "documents": "d", "chats": listed, "tasks": "t"},
            totals=(total, 0),
            chats=chats,
            tasks={},
        )

    before = state({"a": "1", "b": "1"}, 3)
    for after, named in (
        (state({"a": "2", "b": "1"}, 3), "a"),
        # Another one is gone from the page, or from further down.
        (state({"a": "2"}, 2), None),
        (state({"a": "2", "b": "1"}, 2), None),
        (state({"a": "2", "b": "2"}, 3), None),
    ):
        change = after.since(before)
        assert change is not None
        assert (change.parts, change.chat_id) == (["chats"], named)
    assert before.since(before) is None


@both_databases
async def test_an_open_project_follows_the_role_and_ends_with_the_access(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, _ = people
    a = garden.alice.home
    events = garden.app.state.federated_project_events
    member = await join(garden, bob)
    events.limits = StreamLimits(check_seconds=0.5, pause_seconds=0)
    async with bob.opens(member.project_id, project=True) as window:
        await window.hears()
        await garden.change_role(member.grant_id, "viewer")
        await window.hears(names("project"))
        assert (await member.ask())["role"] == "viewer"
        await garden.show(garden.shared["chat"], "private")
        await window.hears(names("chats"))
        await garden.remove(member.grant_id)
        await window.hears(lambda event: event["unavailable"])

    async def account(change: Any, *arguments: Any) -> None:
        async with garden.app.state.session_factory() as session:
            await change(session, garden.alice.email, *arguments)
            await session.commit()

    async def archive() -> None:
        await garden.alice.ask(
            "PATCH", f"/projects/{garden.project_id}", json={"status": "archived"}
        )

    # How it ends, how that is taken back, and whether the stream is told or has to ask.
    ways: list[tuple[str, Any, Any, bool]] = [
        ("removed", lambda: garden.remove(member.grant_id), None, True),
        ("off", lambda: a.manage("set_mode", mode="off"), ("set_mode", {"mode": "open"}), False),
        (
            "blocked",
            lambda: a.manage("block", origin=bob.home.origin),
            ("unblock", {"origin": bob.home.origin}),
            False,
        ),
        ("disabled", lambda: account(disable_user, ADMIN), "enable", False),
        ("archived", archive, None, True),
    ]
    for name, end, resume, told in ways:
        events.limits = StreamLimits(check_seconds=60 if told else 0.5, pause_seconds=0)
        member = await join(garden, bob)
        stream = await listen(member)
        try:
            assert b"data:" in await stream.read(), name
            await end()
            rest = b""
            async with asyncio.timeout(15):
                while part := await stream.read():
                    rest += part
            assert b"data:" not in rest, name
        finally:
            await stream.aclose()
        if resume == "enable":
            await account(enable_user)
        elif resume is not None:
            await a.manage(resume[0], **resume[1])
        if name not in ("removed", "archived"):
            await garden.remove(member.grant_id)


@both_databases
async def test_members_are_told_about_their_role_the_name_and_results(
    people: tuple[Garden, Person, Person],
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob)
    viewer = await join(garden, carol, "viewer")
    await garden.assign(garden.alice)

    async def notes(person: Person, kind: str) -> list[dict[str, Any]]:
        inbox = await person.ask("GET", "/inbox")
        return [item for item in inbox["items"] if item["kind"] == f"federation.{kind}"]

    async def finish(task_id: str) -> None:
        """Announce the result of a task as the delivery of results does it."""
        async with garden.app.state.session_factory() as session:
            row = await session.get(Task, task_id)
            row.delivery_mode = "preferred_channel"
            row.completed_at = datetime.now(UTC)
            await session.commit()
            task = _task_row_to_model(row)
        await fan_out_project_result(task, garden.app.state.session_factory, AsyncMock())

    await finish(garden.hidden["task"])
    await finish(garden.shared["task"])

    async def told() -> bool:
        return len(await notes(bob, "project.result")) == 1

    await eventually(told)
    [note] = await notes(bob, "project.result")
    # The title of the task stays where it is.
    assert "Garden" in note["body"] and "Order seeds" not in json.dumps(note)
    assert SECRET not in json.dumps(note)
    assert note["href"] == f"/projects/{member.project_id}?tab=tasks"
    # A viewer cannot use the agent, so as here they are not told.
    assert await notes(carol, "project.result") == []

    await garden.change_role(member.grant_id, "viewer")
    await garden.alice.ask("PATCH", f"/projects/{garden.project_id}", json={"name": "Orchard"})

    async def renamed() -> bool:
        [listed] = await projects_of(bob)
        [other] = await projects_of(carol)
        return bool(
            (listed["name"], listed["role"], other["name"]) == ("Orchard", "viewer", "Orchard")
        )

    await eventually(renamed)
    [note] = await notes(bob, "share.updated")
    assert "viewer" in note["body"] and note["href"] == f"/projects/{member.project_id}"
    # A new name is no news for the inbox, and nothing is told twice.
    assert await notes(carol, "share.updated") == []
    assert len(await notes(bob, "project.result")) == 1
    assert viewer.project_id != member.project_id
