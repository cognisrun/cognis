"""A member on another instance works with the agents of a project (spec 08, section 12)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from cognis.core.a2a import remote_tasks
from cognis.core.a2a.messages import ChatChoice
from cognis.core.executor_rules import work_audience
from cognis.core.federation import project_reads, shared_projects
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationUnreachableError,
)
from cognis.core.title_policy import INTARIS_TITLE_KEY
from cognis.store.federation_models import A2ARemoteTaskRow, A2ATaskRow
from cognis.store.models import (
    Conversation,
    DirectTurnRequestRow,
    NotificationRow,
    StepProfileRow,
)
from cognis.store.project_queries import remove_project_agent
from cognis.store.queries import (
    create_skill,
    get_agent,
    get_conversation,
    update_conversation_context_data,
)
from cognis.store.step_profiles import bump_step_profile_revision
from tests.unit.a2a_client_env import Chat
from tests.unit.a2a_env import Gate, fast_takeover
from tests.unit.federation_channels_env import soon
from tests.unit.federation_documents_env import Person
from tests.unit.federation_projects_env import QUESTION, SECRET, Garden, Member, equip
from tests.unit.scripted_services import Chunk, ModelRequest, Services, call, say
from tests.unit.test_a2a_live import (
    LONG,
    QUESTIONS,
    Watch,
    Wire,
    one_question,
    questions_of,
    reply,
)
from tests.unit.test_federation_projects import (
    both_databases,
    join,
    people,  # noqa: F401 - fixture
    projects_of,
    services,  # noqa: F401 - fixture
)
from tests.unit.test_federation_two_instances import (
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
)


class OwnChat:
    """A chat that somebody has on their own instance, used as their browser uses it."""

    def __init__(self, person: Person, conversation: dict[str, Any]) -> None:
        self.person = person
        self.conversation = conversation
        self.id = str(conversation["conversation_id"])

    @classmethod
    async def start(cls, person: Person, agent_id: str, **options: Any) -> OwnChat:
        body = {"agent_id": agent_id, "context": {"type": "web"}, **options}
        return cls(person, await person.ask("POST", "/conversations", json=body))

    async def said(self, role: str) -> list[str]:
        snapshot = await self.person.ask("GET", f"/chat/v2/conversations/{self.id}/snapshot")
        return [
            item["content"]
            for item in snapshot["timeline"]["items"]
            if item["kind"] == "message" and item["role"] == role
        ]

    async def turn(self) -> DirectTurnRequestRow:
        async with self.person.home.app.state.session_factory() as session:
            row: DirectTurnRequestRow = (
                await session.scalars(
                    select(DirectTurnRequestRow)
                    .where(DirectTurnRequestRow.conversation_id == self.id)
                    # Not by the time: SQLite notes whole seconds, and two turns fit into one.
                    .order_by(DirectTurnRequestRow.admission_order.desc())
                )
            ).first()
        return row

    async def send(self, text: str, *, status: str = "completed") -> None:
        """Write a message, and wait until its turn ended like this."""
        key = uuid.uuid4().hex
        await self.person.ask(
            "PUT",
            f"/chat/v2/conversations/{self.id}/messages/{key}",
            json={"client_message_id": key, "content": text},
        )
        await self._ends(status)

    async def retry(self, turn_id: str, *, status: str) -> None:
        """Send the message of a failed turn again, and wait until the new one ended."""
        await self.person.ask(
            "POST",
            f"/chat/v2/conversations/{self.id}/turns/{turn_id}/retry",
            json={"client_txn_id": uuid.uuid4().hex},
        )
        assert (await self.turn()).turn_id != turn_id
        await self._ends(status)

    async def _ends(self, status: str) -> None:
        async def ended() -> bool:
            turn = await self.turn()
            return turn is not None and turn.status in {"completed", "failed", "cancelled"}

        await soon(ended)
        assert (await self.turn()).status == status

    async def show(self, visibility: str) -> None:
        await self.person.ask("PATCH", f"/conversations/{self.id}", json={"visibility": visibility})

    async def choose(self, visibility: str) -> tuple[int, str]:
        """Flip the switch. Returns the answer, and what the switch shows then."""
        path = f"/conversations/{self.id}"
        answer = await self.person.call("PATCH", path, json={"visibility": visibility})
        return answer.status_code, (await self.person.ask("GET", path))["visibility"]


async def agent_of(member: Member, owner: Person) -> str:
    """Return the ID under which a member's instance offers somebody's agent."""
    [agent] = [
        agent
        for agent in (await member.ask())["agents"]
        if agent["owner"]["handle"] == owner.handle
    ]
    return str(agent["agent_id"])


async def titles(member: Member) -> dict[str, dict[str, Any]]:
    return {chat["chat_id"]: chat for chat in (await member.ask("/chats"))["items"]}


@both_databases
async def test_a_member_chats_with_an_agent_of_the_project(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob)
    viewer = await join(garden, carol, "viewer")
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Sow the kale in June.")]

    chat = await OwnChat.start(bob, await agent_of(member, garden.alice))
    assert chat.conversation["visibility"] == "project"
    assert chat.conversation["remote_agent"]["project_name"] == "Garden"
    await chat.send("When do I sow kale?")
    assert await chat.said("assistant") == ["Sow the kale in June."]

    # The agent works with the project, and with nothing of it that stays on its instance.
    [asked] = services.model.about("When do I sow kale?")
    assert "Beans and *kale*" in asked.text and f"{SECRET} instructions" in asked.text
    assert f"{SECRET} source" not in asked.text and f"/{SECRET}/path" not in asked.text
    assert "skill_load" in asked.tools
    assert not asked.tools & {"bash", "read", "get_project", "list_projects", "artifact_search"}

    # Everybody in the project reads it under bob's name, wherever they are.
    [theirs] = [
        item
        for item in (await viewer.ask("/chats"))["items"]
        if item["author"]["handle"] == bob.handle
    ]
    assert (theirs["is_mine"], theirs["conversation_id"], theirs["visibility"]) == (
        False,
        None,
        "project",
    )
    assert theirs["title"] == "When do I sow kale?"
    view = await viewer.ask(f"/chats/{theirs['chat_id']}")
    assert [message["content"] for message in view["messages"]] == [
        "When do I sow kale?",
        "Sow the kale in June.",
    ]
    listed = await garden.dora.ask("GET", f"/projects/{garden.project_id}/conversations?limit=100")
    [here] = [item for item in listed if item["conversation_id"] == theirs["chat_id"]]
    assert here["author"]["handle"] == bob.handle
    assert here["is_readonly_for_caller"] is True
    # Bob finds his own copy, where he can go on.
    [mine] = [item for item in (await member.ask("/chats"))["items"] if item["is_mine"]]
    assert (mine["conversation_id"], mine["has_unread"]) == (chat.id, False)
    async with garden.app.state.session_factory() as session:
        row = await session.get(Conversation, theirs["chat_id"])
        assert row.user_email == garden.alice.email
        assert row.project_id == garden.project_id
        audience = await work_audience(
            session, user_email=row.user_email, conversation_id=row.conversation_id
        )
        assert audience == {"federated"}


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_an_agent_has_only_the_skills_of_the_project(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    # Both are alice's, and only one of them is shared with the project.
    async with garden.app.state.session_factory() as session:
        ours = await create_skill(
            session,
            name="composting",
            instructions="Turn the heap every week.",
            owner_email=garden.alice.email,
        )
        hers = await create_skill(
            session,
            name=f"{SECRET} skill",
            instructions=f"{SECRET} know-how",
            owner_email=garden.alice.email,
        )
        await session.commit()
    await garden.alice.ask(
        "POST",
        f"/skills/{ours.skill_id}/shares",
        json={"audience_type": "project", "audience_id": garden.project_id},
    )
    chat = await OwnChat.start(bob, await agent_of(member, garden.alice))
    got = {}
    for skill in (ours, hers):
        services.model.answer = lambda request, skill=skill: (
            [say("Done.")]
            if request.tool_results
            else [call("skill_load", skill_id=skill.skill_id)]
        )
        await chat.send(f"Load {skill.skill_id}")
        got[skill.skill_id] = json.dumps(
            [request.messages for request in services.model.about(f"Load {skill.skill_id}")],
            default=str,
        )
    assert "Turn the heap every week." in got[ours.skill_id]
    assert f"{SECRET} know-how" not in got[hers.skill_id]
    # Nor does the agent learn from a list that there is another one.
    assert f"{SECRET} skill" not in "".join(got.values())

    # Whoever chose the tools for people elsewhere decided about the ones for projects too.
    async with garden.app.state.session_factory() as session:
        chosen = {"tool_overrides": {"include": ["builtin:get_current_datetime"], "exclude": []}}
        session.add(
            StepProfileRow(profile_id="clock-only", name="Clock", mode="hard", config=chosen)
        )
        await bump_step_profile_revision(session, updated_by=garden.alice.email)
        agent = await get_agent(session, garden.alice.agent_id)
        agent.federation_step_profile_id = "clock-only"
        await session.commit()
    services.model.answer = lambda request: [say("Ten.")]
    await chat.send("What time is it?")
    # Bob's instance can answer, so the agent can ask him something with every choice of tools.
    tools = services.model.about("What time is it?")[-1].tools
    assert tools == {"get_current_datetime", "request_user_input"}


@both_databases
async def test_a_private_chat_is_seen_by_nobody_else(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, carol = people
    member, other = await join(garden, bob), await join(garden, carol)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say(f"{SECRET} answer")]
    agent = await agent_of(member, garden.alice)
    before = set(await titles(other))

    async def others_see(chat_id: str) -> tuple[bool, bool, int, int]:
        listed = await garden.dora.ask(
            "GET", f"/projects/{garden.project_id}/conversations?limit=100"
        )
        opened = await garden.dora.call("GET", f"/chat/v2/conversations/{chat_id}/snapshot")
        return (
            chat_id in await titles(other),
            chat_id in {item["conversation_id"] for item in listed},
            await other.status(f"/chats/{chat_id}"),
            opened.status_code,
        )

    chat = await OwnChat.start(bob, agent, visibility="private")
    await chat.send(f"{SECRET} question")
    [chat_id] = [item["chat_id"] for item in (await titles(member)).values() if item["is_mine"]]
    assert await others_see(chat_id) == (False, False, 404, 404)
    assert set(await titles(other)) == before
    assert SECRET not in await other.everything()

    await chat.show("project")
    assert await others_see(chat_id) == (True, True, 200, 200)
    async with bob.home.app.state.session_factory() as session:
        context_id = await session.scalar(select(A2ARemoteTaskRow.context_id))
    assert context_id is not None
    # Whoever else has a link to it cannot change it. Neither can the agent's owner share it.
    foreign = await other.send(
        f"projects/{other.grant_id}/own-chats/visibility",
        method="PUT",
        body={"visibility": "private", "number": 2**52, "chats": [chat_id, context_id]},
    )
    assert (foreign.status, json.loads(foreign.body)) == (200, {"chats": []})
    assert await others_see(chat_id) == (True, True, 200, 200)
    await chat.show("private")
    assert await others_see(chat_id) == (False, False, 404, 404)
    refused = await garden.alice.call(
        "PATCH", f"/conversations/{chat_id}", json={"visibility": "project"}
    )
    assert refused.status_code == 409
    assert await others_see(chat_id) == (False, False, 404, 404)

    # What bob deletes is not shown any more either.
    await chat.show("project")
    await bob.ask("DELETE", f"/conversations/{chat.id}")
    assert await others_see(chat_id) == (False, False, 404, 404)

    # Leaving can take back what is shared.
    second = await OwnChat.start(bob, agent)
    await second.send("Something for everybody")
    [second_id] = [
        item["chat_id"]
        for item in (await titles(member)).values()
        if item["conversation_id"] == second.id
    ]
    assert await others_see(second_id) == (True, True, 200, 200)
    await member.call("POST", "/leave", params={"make_private": "true"})
    assert await others_see(second_id) == (False, False, 404, 404)


@both_databases
async def test_a_chat_is_private_only_when_the_other_instance_knows_it(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garden, bob, carol = people
    member, other = await join(garden, bob), await join(garden, carol)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Noted.")]
    agent = await agent_of(member, garden.alice)
    before = set(await titles(other))
    monkeypatch.setattr(remote_tasks, "_SEND_PATIENCE", timedelta(0))
    arrives = True
    request = FederationHttpClient.request

    async def lose(self: Any, origin: str, method: str, target: str, **options: Any) -> Any:
        if not target.endswith("/message:send"):
            return await request(self, origin, method, target, **options)
        if arrives:
            await request(self, origin, method, target, **options)
        raise FederationUnreachableError

    monkeypatch.setattr(FederationHttpClient, "request", lose)
    # The message arrived, and bob's instance never heard of it.
    chat = await OwnChat.start(bob, agent)
    await chat.send("Something about bob", status="failed")
    assert len(set(await titles(other)) - before) == 1
    assert await chat.choose("private") == (200, "private")
    assert set(await titles(other)) == before

    # It did not arrive, as far as anybody can tell now.
    arrives = False
    chat = await OwnChat.start(bob, agent)
    await chat.send("Something else", status="failed")
    assert await chat.choose("private") == (409, "project")
    monkeypatch.setattr(shared_projects, "_MAY_ARRIVE", timedelta(0))
    assert await chat.choose("private") == (200, "private")

    # Another window sends the lost message again at any moment of the choice. Now it arrives,
    # and its answer is lost once more.
    projects = bob.home.app.state.federation_sharing.projects
    for moment, first in (("_choose", True), ("_sent", True), ("_show", True), ("_show", False)):
        arrives = False
        chat = await OwnChat.start(bob, agent)
        await chat.send("Once more", status="failed")
        lost = await chat.turn()
        arrives = True
        go_on = getattr(projects, moment)

        async def after_the_retry(
            *arguments: Any,
            moment: str = moment,
            first: bool = first,
            chat: OwnChat = chat,
            turn_id: str = lost.turn_id,
            go_on: Any = go_on,
            **options: Any,
        ) -> Any:
            monkeypatch.setattr(projects, moment, go_on)
            if first:
                await chat.retry(turn_id, status="failed")
                return await go_on(*arguments, **options)
            # Nothing looks for the message any more, so it has to carry the choice itself.
            result = await go_on(*arguments, **options)
            await chat.retry(turn_id, status="failed")
            return result

        monkeypatch.setattr(projects, moment, after_the_retry)
        assert await chat.choose("private") == (200, "private"), moment
        mine = [chat for chat in (await titles(member)).values() if chat["title"] == "Once more"]
        assert mine and {chat["visibility"] for chat in mine} == {"private"}, moment
        assert set(await titles(other)) == before, moment
    monkeypatch.setattr(FederationHttpClient, "request", request)

    # A message that is not taken in the end leaves nothing for the others to see.
    tasks = garden.app.state.a2a_tasks
    open_conversation = tasks._open_conversation
    opened = []

    async def then_the_role_ends(*arguments: Any) -> str:
        opened.append(await open_conversation(*arguments))
        await garden.change_role(member.grant_id, "viewer")
        return str(opened[-1])

    monkeypatch.setattr(tasks, "_open_conversation", then_the_role_ends)
    chat = await OwnChat.start(bob, agent)
    await chat.send(f"{SECRET} question", status="failed")
    assert opened
    assert set(await titles(other)) == before
    assert await other.status(f"/chats/{opened[0]}") == 404
    listed = await garden.dora.ask("GET", f"/projects/{garden.project_id}/conversations")
    assert opened[0] not in {item["conversation_id"] for item in listed}


@both_databases
async def test_the_last_choice_counts_on_both_sides_whatever_arrives_first(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garden, bob, carol = people
    member, other = await join(garden, bob), await join(garden, carol)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Noted.")]
    before = set(await titles(other))
    chat = await OwnChat.start(bob, await agent_of(member, garden.alice))
    await chat.send("Something about bob")
    request = FederationHttpClient.request

    async def two_windows(first: str, then: str, *, delayed: str) -> tuple[int, str]:
        """Choose twice, while the first request or its answer is still on its way."""
        reached, release = asyncio.Event(), asyncio.Event()
        waits = True

        async def slow(self: Any, origin: str, method: str, target: str, **options: Any) -> Any:
            nonlocal waits
            if not waits or not target.endswith("/own-chats/visibility"):
                return await request(self, origin, method, target, **options)
            waits = False
            if delayed == "answer":
                answer = await request(self, origin, method, target, **options)
            reached.set()
            await release.wait()
            if delayed == "request":
                answer = await request(self, origin, method, target, **options)
            return answer

        monkeypatch.setattr(FederationHttpClient, "request", slow)
        early = asyncio.create_task(chat.choose(first))
        await reached.wait()
        try:
            assert await chat.choose(then) == (200, then)
        finally:
            release.set()
            monkeypatch.setattr(FederationHttpClient, "request", request)
            result = await early
        return result

    for delayed in ("request", "answer"):
        for first, then in (("private", "project"), ("project", "private")):
            assert await two_windows(first, then, delayed=delayed) == (200, then), delayed
            seen = len(set(await titles(other)) - before)
            assert seen == (1 if then == "project" else 0), (first, delayed)

    # The project shares the chat, and bob's instance does not hear that it did.
    async def lose(self: Any, origin: str, method: str, target: str, **options: Any) -> Any:
        await request(self, origin, method, target, **options)
        raise FederationUnreachableError

    monkeypatch.setattr(FederationHttpClient, "request", lose)
    status, shown = await chat.choose("project")
    assert (status, shown) == (503, "project")
    monkeypatch.setattr(FederationHttpClient, "request", request)
    assert len(set(await titles(other)) - before) == 1

    # Another window shares the chat again while it is being deleted.
    manager = bob.home.app.state.session_manager
    delete = manager.soft_delete_conversation
    raced = []

    async def after_the_other_window(conversation_id: str) -> bool:
        raced.append(await chat.choose("project"))
        return bool(await delete(conversation_id))

    monkeypatch.setattr(manager, "soft_delete_conversation", after_the_other_window)
    await bob.ask("DELETE", f"/conversations/{chat.id}")
    assert raced == [(409, "private")]
    assert set(await titles(other)) == before


@both_databases
async def test_a_choice_survives_a_title_that_was_found_meanwhile(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Noted.")]
    chat = await OwnChat.start(bob, await agent_of(member, garden.alice))
    await chat.send("Something about bob")
    [chat_id] = [key for key, item in (await titles(member)).items() if item["is_mine"]]
    sessions = garden.app.state.session_factory
    async with sessions() as session:
        # Whoever writes the context replaces all of it with what they read before.
        old = dict((await get_conversation(session, chat_id)).context_data)
        await chat.show("private")
        old[INTARIS_TITLE_KEY] = "Beans"
        assert await update_conversation_context_data(session, chat_id, context_data=old)
        await session.commit()
    async with sessions() as session:
        after = await get_conversation(session, chat_id)
        assert after.context_data[INTARIS_TITLE_KEY] == "Beans"
        choice = ChatChoice.of(after)
        assert (after.visibility, choice.shared) == ("private", False)
        assert choice.number > 0


@both_databases
async def test_whoever_was_removed_can_still_hide_and_delete_their_chats(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, carol = people
    member, other = await join(garden, bob), await join(garden, carol)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Noted.")]
    # A chat of somebody else in this project, and one of his own in another project.
    chat = await OwnChat.start(carol, await agent_of(other, garden.alice))
    await chat.send("Something about carol")
    await garden.assign(garden.alice, project_id=garden.other_id)
    grant = await garden.alice.ask(
        "POST",
        f"/projects/{garden.other_id}/grants",
        json={"grantee_user_email": bob.handle, "permission": "member"},
    )
    elsewhere = Member(bob, garden, grant["grant_id"], await bob.receive(grant["grant_id"]))
    chat = await OwnChat.start(bob, await agent_of(elsewhere, garden.alice))
    await chat.send("Something in another project")

    async def not_his() -> list[Any]:
        async with garden.app.state.session_factory() as session:
            rows = await session.execute(
                select(A2ATaskRow.context_id, A2ATaskRow.message_id, Conversation.visibility)
                .join(Conversation, Conversation.conversation_id == A2ATaskRow.conversation_id)
                .where(
                    Conversation.title.in_(
                        ["Something about carol", "Something in another project"]
                    )
                )
            )
            return list(rows.tuples())

    before = set(await titles(other))
    agent = await agent_of(member, garden.alice)
    hidden, deleted, kept = [await OwnChat.start(bob, agent) for _ in range(3)]
    for chat in (hidden, deleted, kept):
        await chat.send("Something about bob")
    assert len(set(await titles(other)) - before) == 3
    await garden.remove(member.grant_id)
    # What he showed stays, as when somebody here is removed, until he takes it back.
    assert len(set(await titles(other)) - before) == 3
    assert await hidden.choose("private") == (200, "private")
    assert len(set(await titles(other)) - before) == 2
    status, _ = await hidden.choose("project")
    assert status == 410
    assert len(set(await titles(other)) - before) == 2
    await bob.ask("DELETE", f"/conversations/{deleted.id}")
    assert len(set(await titles(other)) - before) == 1

    # Under the ended grant he can name only his own chats of this project.
    path = f"projects/{member.grant_id}/own-chats/visibility"
    choice = {"visibility": "private", "number": 2**52}
    chats = await not_his()
    assert len(chats) == 2
    names = [name for context_id, message_id, _ in chats for name in (context_id, message_id)]
    for name in (*names, f"msg_{'0' * 40}"):
        answer = await member.send(path, method="PUT", body={**choice, "chats": [name]})
        assert (answer.status, json.loads(answer.body)) == (200, {"chats": []})
    assert {visibility for _, _, visibility in await not_his()} == {"project"}
    foreign = await other.send(path, method="PUT", body={**choice, "chats": names})
    assert foreign.status == 404

    # Nobody hides it while the two instances do not work together, whichever side ended that.
    # He is told so, and can still delete it here.
    path = f"/conversations/{kept.id}"
    for home in (bob.home, garden.alice.home):
        await home.manage("set_mode", mode="off")
        refused = await bob.call("DELETE", path)
        assert refused.status_code == 409, refused.text
        assert "still_shared_elsewhere" in refused.text
        await home.manage("set_mode", mode="open")
    assert len(set(await titles(other)) - before) == 1
    # The other instance is back when he decides that. It is not asked, and goes on showing it.
    await bob.ask("DELETE", path, params={"only_here": "true"})
    assert (await bob.call("GET", path)).status_code == 404
    assert len(set(await titles(other)) - before) == 1


@both_databases
async def test_leaving_hides_also_a_chat_that_begins_meanwhile(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garden, bob, carol = people
    member, other = await join(garden, bob), await join(garden, carol)
    await garden.assign(garden.alice)
    services.model.answer = lambda request: [say("Noted.")]
    before = set(await titles(other))
    agent = await agent_of(member, garden.alice)
    admitted, waiting = await OwnChat.start(bob, agent), await OwnChat.start(bob, agent)
    tasks = garden.app.state.a2a_tasks
    grants = garden.app.state.federation_sharing.grants
    open_conversation, decline = tasks._open_conversation, grants.decline
    reached, release = asyncio.Event(), asyncio.Event()

    async def pause(*arguments: Any) -> str:
        conversation_id = await open_conversation(*arguments)
        reached.set()
        await release.wait()
        return str(conversation_id)

    async def ends_after_another_chat(*arguments: Any) -> Any:
        # One message is admitted at the last moment, and one is only on its way. The person's
        # instance also declines the grant itself later, when nothing is admitted any more.
        monkeypatch.setattr(grants, "decline", decline)
        monkeypatch.setattr(tasks, "_open_conversation", open_conversation)
        await admitted.send("The last one")
        assert len(set(await titles(other)) - before) == 1
        return await decline(*arguments)

    monkeypatch.setattr(tasks, "_open_conversation", pause)
    late = asyncio.create_task(waiting.send("Too late", status="failed"))
    await reached.wait()
    monkeypatch.setattr(grants, "decline", ends_after_another_chat)
    left = await member.call("POST", "/leave", params={"make_private": "true"})
    release.set()
    await late
    assert left.status_code == 200, left.text
    assert await projects_of(bob) == []
    assert set(await titles(other)) == before
    for chat in (admitted, waiting):
        shown = await bob.ask("GET", f"/conversations/{chat.id}")
        assert shown["visibility"] == "private"
    # The request can be repeated, also now that the access ended, and by nobody else.
    monkeypatch.setattr(grants, "decline", decline)
    path = f"projects/{member.grant_id}/leave"
    again = await member.send(path, method="POST", body={"make_private": True})
    assert again.status == 200
    foreign = await other.send(path, method="POST", body={"make_private": True})
    assert foreign.status == 404

    # A request to share was allowed, and he leaves before it is carried out.
    member = await join(garden, bob)
    chat = await OwnChat.start(bob, await agent_of(member, garden.alice), visibility="private")
    await chat.send("Only for me")
    lock = project_reads.lock_conversation

    async def leaves_first(*arguments: Any) -> Any:
        monkeypatch.setattr(project_reads, "lock_conversation", lock)
        gone = await member.send(
            f"projects/{member.grant_id}/leave", method="POST", body={"make_private": True}
        )
        assert gone.status == 200
        return await lock(*arguments)

    monkeypatch.setattr(project_reads, "lock_conversation", leaves_first)
    refused = await bob.call("PATCH", f"/conversations/{chat.id}", json={"visibility": "project"})
    assert project_reads.lock_conversation is lock
    # Refused because he left, and not for any other reason.
    assert refused.status_code == 410, refused.text
    assert set(await titles(other)) == before


@both_databases
async def test_an_agent_of_somebody_else_needs_their_consent(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    services.model.answer = lambda request: [say("Yes.")]
    await garden.assign(garden.dora)
    assert (await member.ask())["agents"] == []
    alias = f"fed_{member.project_id}-{garden.dora.agent_id}"
    refused = await bob.call(
        "POST", "/conversations", json={"agent_id": alias, "context": {"type": "web"}}
    )
    assert refused.status_code in {404, 409}, refused.text

    # The project's owner cannot decide it, only dora, whose agent it is.
    consent = f"/agents/{garden.dora.agent_id}/projects/{garden.project_id}"
    allow = {"shared_with_remote_members": True}
    assert (await garden.alice.call("PATCH", consent, json=allow)).status_code == 404
    assert (await member.ask())["agents"] == []
    answer = await garden.dora.ask("PATCH", consent, json=allow)
    assert answer["shared_with_remote_members"] is True
    [listed] = await garden.dora.ask("GET", f"/agents/{garden.dora.agent_id}/projects")
    assert (listed["shared_with_members"], listed["shared_with_remote_members"]) == (True, True)
    assert await agent_of(member, garden.dora) == alias
    chat = await OwnChat.start(bob, alias)
    await chat.send("May I water the beans?")
    async with garden.app.state.session_factory() as session:
        [asked] = services.model.about("May I water the beans?")
        assert f"{SECRET} prompt" in asked.text
        [row] = [
            await session.get(Conversation, item["chat_id"])
            for item in (await titles(member)).values()
            if item["is_mine"]
        ]
        # It works as dora's agent, at her expense, and not as the project's owner.
        assert (row.user_email, row.agent_id) == (garden.dora.email, garden.dora.agent_id)

    await garden.dora.ask("PATCH", consent, json={"shared_with_remote_members": False})
    assert (await member.ask())["agents"] == []
    await chat.send("And today?", status="failed")
    assert services.model.about("And today?") == []


@both_databases
async def test_the_work_of_an_agent_ends_with_the_role_and_the_assignment(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, carol = people
    member = await join(garden, bob)
    viewer = await join(garden, carol, "viewer")
    services.model.answer = lambda request: [say("Yes.")]
    await garden.assign(garden.alice)
    # A viewer has no agents, whatever their own instance sends.
    assert (await viewer.ask())["agents"] == []
    card = f"{viewer.grant_id}-{garden.alice.agent_id}"
    assert await a2a(viewer, card) == 404
    alias = await agent_of(member, garden.alice)
    mine = f"{member.grant_id}-{garden.alice.agent_id}"
    assert await a2a(member, mine) == 200
    # Neither the agent without the project, nor another person's grant, nor another agent.
    for path in (garden.alice.agent_id, card, f"{member.grant_id}-{garden.dora.agent_id}"):
        assert await a2a(member, path) == 404, path

    chat = await OwnChat.start(bob, alias)
    await chat.send("First")
    await garden.change_role(member.grant_id, "viewer")
    assert await a2a(member, mine) == 404
    await chat.send("Second", status="failed")
    # He still reads it, as everybody does.
    assert [item["is_mine"] for item in (await titles(member)).values()].count(True) == 1
    await garden.change_role(member.grant_id, "member")
    assert await a2a(member, mine) == 200
    async with garden.app.state.session_factory() as session:
        await remove_project_agent(session, garden.project_id, garden.alice.agent_id)
        await session.commit()
    assert await a2a(member, mine) == 404
    for unanswered in ("Second",):
        assert services.model.about(unanswered) == []


async def a2a(member: Member, agent: str) -> int:
    """Ask for the card of an agent as the member's instance does."""
    from cognis.core.federation.identity import parse_handle

    answer = await member.person.home.federation.runtime.client.request(
        member.garden.alice.home.origin,
        "GET",
        f"/a2a/v1/agents/{agent}/agent-card.json",
        subject=parse_handle(member.person.handle),
        body=b"",
        headers={"A2A-Version": "1.0"},
        max_response_bytes=64 * 1024,
    )
    return int(answer.status)


# --- While the agent works ---


@both_databases
async def test_a_member_follows_and_answers_an_agent_of_the_project(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    wire = Wire()
    wire.install(monkeypatch)
    listened = []
    open_events = FederationHttpClient.open_events

    async def listen(client: Any, origin: str, target: str, **options: Any) -> Any:
        listened.append(target)
        return await open_events(client, origin, target, **options)

    monkeypatch.setattr(FederationHttpClient, "open_events", listen)

    async def progress(owner_email: str, conversation_id: str) -> list[str]:
        # As Intaris, which shows a session to nobody but its owner.
        return ["date and time"] if owner_email == garden.alice.email else []

    monkeypatch.setattr(garden.app.state.a2a_tasks, "_progress", progress)
    gates = [Gate() for _ in range(3)]

    async def work(request: ModelRequest) -> AsyncIterator[Chunk]:
        if not request.tool_results:
            yield say(LONG)
            await gates[0].wait()
            yield call("get_current_datetime")
        elif len(request.tool_results) == 1:
            await gates[1].wait()
            yield call("request_user_input", questions=QUESTIONS)
        else:
            yield say(LONG)
            await gates[2].wait()
            yield say("Ferns.")

    services.model.answer = work
    chat = await Chat.start(bob.home, await agent_of(member, garden.alice))
    await chat.send("Where do ferns grow?")
    watch = Watch(chat)
    await watch.shows(LONG)
    await watch.until(
        lambda: watch.activities[-1] == {"working_on": ["date and time"], "waits_for_owner": False}
    )
    # It was only a remark before a tool, so it is taken back.
    gates[0].opened.set()
    await gates[1].until_reached()
    await watch.shows("")
    gates[1].opened.set()
    question = await one_question(chat)
    for here in (garden.alice, garden.dora):
        assert await here.ask("GET", "/notifications", params={"status": "pending"}) == []
    await reply(chat, question, "Sunday")
    await watch.shows(LONG)
    gates[2].opened.set()
    assert (await chat.idle()).status == "completed"
    await watch.end()
    assert (await chat.said("assistant"))[-1] == LONG + "Ferns."
    assert await questions_of(chat) == []

    # All of it went to the agent of the project, as one task with one answer.
    agent = f"{member.grant_id}-{garden.alice.agent_id}"
    async with garden.app.state.session_factory() as session:
        [task] = await session.scalars(select(A2ATaskRow))
    assert (task.project_id, task.agent_id) == (garden.project_id, garden.alice.agent_id)
    assert set(listened) >= {f"/a2a/v1/agents/{agent}/tasks/{task.task_id}:subscribe"}
    assert [sent.get("taskId") for sent in wire.sent] == [None, task.task_id]
    # Alice's instance refused nothing. Bob's would recover from that, only later.
    assert b"request_error" not in wire.received
    assert '"sun"' in services.model.about("Where do ferns grow?")[-1].tool_results[-1]


@both_databases
@pytest.mark.parametrize("end", ["removal", "role", "assignment", "consent", "block"])
async def test_the_end_of_the_access_ends_the_work_the_stream_and_the_question(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    # Only somebody else than the project's owner has to agree, or can block him in it.
    others = end in {"consent", "block"}
    owner = garden.dora if others else garden.alice
    await garden.assign(owner, remote=True if others else None)
    agent = await agent_of(member, owner)
    streams = garden.app.state.a2a_task_streams

    async def allow(remote: bool) -> None:
        path = f"/agents/{owner.agent_id}/projects/{garden.project_id}"
        await owner.ask("PATCH", path, json={"shared_with_remote_members": remote})

    async def end_access() -> None:
        if end == "removal":
            await garden.remove(member.grant_id)
        elif end == "role":
            await garden.change_role(member.grant_id, "viewer")
        elif end == "consent":
            await allow(False)
        elif end == "block":
            await owner.ask("POST", "/federation/blocks", json={"target": bob.handle})
        else:
            async with garden.app.state.session_factory() as session:
                await remove_project_agent(session, garden.project_id, owner.agent_id)
                await session.commit()

    async def restore() -> None:
        nonlocal member, agent
        if end == "removal":
            member = await join(garden, bob)
        elif end == "role":
            await garden.change_role(member.grant_id, "member")
        elif end == "consent":
            await allow(True)
        elif end == "block":
            [block] = await owner.ask("GET", "/federation/blocks")
            await owner.ask("DELETE", f"/federation/blocks/{block['block_id']}")
        else:
            await garden.assign(owner)
        agent = await agent_of(member, owner)

    async def ended_there() -> A2ATaskRow:
        """Wait until nothing of the last task is left, and return it."""
        async with garden.app.state.session_factory() as session:

            async def stopped() -> bool:
                await session.rollback()
                statuses = await session.scalars(
                    select(DirectTurnRequestRow.status)
                    .join(
                        A2ATaskRow,
                        A2ATaskRow.conversation_id == DirectTurnRequestRow.conversation_id,
                    )
                    .distinct()
                )
                ends = await session.execute(select(A2ATaskRow.state, A2ATaskRow.error_code))
                return set(statuses) == {"cancelled"} and set(ends.tuples()) == {
                    ("rejected", "access_ended")
                }

            await soon(stopped)
            latest = select(A2ATaskRow).order_by(A2ATaskRow.created_at.desc()).limit(1)
            return (await session.scalars(latest)).one()

    async def question_there(question_id: str) -> NotificationRow:
        async with garden.app.state.session_factory() as session:
            return await session.get_one(NotificationRow, question_id)

    # While it writes. The model never says its next word, so only a stop ends its turn.
    gate = Gate()
    wire = Wire()
    wire.install(monkeypatch)

    async def write(_: ModelRequest) -> AsyncIterator[Chunk]:
        yield say(LONG)
        await gate.wait()
        yield say("AFTER THE END " * 40)

    services.model.answer = write
    chat = await Chat.start(bob.home, agent)
    await chat.send("Where do ferns grow?")
    watch = Watch(chat)
    await watch.shows(LONG)
    [stream] = streams._places.held
    await end_access()
    assert (await chat.idle()).status == "failed"
    assert (await chat.messages_to_agent())[-1].error_code == "remote_agent_access_ended"
    await watch.shows("")
    await watch.end()
    await ended_there()
    gate.opened.set()
    assert stream not in streams._places.held
    assert b"AFTER THE END" not in wire.received
    assert await chat.said("assistant") == []

    # While it waits for an answer: he is not asked any more, and neither does the agent wait.
    await restore()
    services.model.answer = lambda request: [call("request_user_input", questions=QUESTIONS)]
    chat = await Chat.start(bob.home, agent)
    await chat.send("Plan a walk.")
    await one_question(chat)
    async with garden.app.state.session_factory() as session:
        asked = await session.scalar(
            select(A2ATaskRow.question_id).where(A2ATaskRow.question_id.is_not(None))
        )
    assert (await question_there(asked)).status == "pending"
    await end_access()
    assert (await chat.idle()).status == "failed"
    assert (await chat.messages_to_agent())[-1].error_code == "remote_agent_access_ended"
    assert await questions_of(chat) == []
    assert (await ended_there()).question_id is None
    assert (await question_there(asked)).status != "pending"

    # An answer that is on its way when it ends is late.
    await restore()
    chat = await Chat.start(bob.home, agent)
    await chat.send("Plan a trip.")
    question = await one_question(chat)
    notifications = garden.app.state.notification_service
    resolve, late = notifications.resolve, []

    async def after_the_end(*arguments: Any, **options: Any) -> Any:
        monkeypatch.setattr(notifications, "resolve", resolve)
        await end_access()
        late.append(await resolve(*arguments, **options))
        return late[0]

    monkeypatch.setattr(notifications, "resolve", after_the_end)
    await reply(chat, question, "Sunday")
    assert (await chat.idle()).status == "failed"
    await ended_there()
    assert late == [False]
    assert len(services.model.about("Plan a trip.")) == 1


@both_databases
@pytest.mark.parametrize("paths", ["/", "/a2a/"], ids=["everything", "agents"])
async def test_a_404_from_somebody_else_ends_no_turn(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    paths: str,
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    gate = Gate()
    services.model.answer = gate.answer(say("In the shade."))
    chat = await Chat.start(bob.home, await agent_of(member, garden.alice))
    await chat.send("Where do ferns grow?")
    await gate.until_reached()
    streams = garden.app.state.a2a_task_streams

    async def followed() -> bool:
        return len(streams._places.held) == 1

    await soon(followed)
    theirs, seen = garden.alice.home.origin, []
    request, open_events = FederationHttpClient.request, FederationHttpClient.open_events

    async def in_front(client: Any, origin: Any, method: str, target: str, **more: Any) -> Any:
        if origin != theirs or not target.startswith(paths):
            return await request(client, origin, method, target, **more)
        seen.append(target)
        return FederationResponse(404, httpx.Headers({"Content-Type": "text/html"}), b"<html>")

    async def no_stream(client: Any, origin: Any, target: str, **more: Any) -> Any:
        if origin != theirs:
            return await open_events(client, origin, target, **more)
        raise FederationUnreachableError

    # While it restarts, something else says 404: about the task and the project, or only about
    # the task and the agent, and the project is there.
    with monkeypatch.context() as patch:
        patch.setattr(FederationHttpClient, "request", in_front)
        patch.setattr(FederationHttpClient, "open_events", no_stream)
        for stream in list(streams._places.held):
            stream.end()
        [before] = await chat.messages_to_agent()

        async def looked() -> bool:
            [row] = await chat.messages_to_agent()
            return row.version > before.version and any("/tasks/" in target for target in seen)

        await soon(looked)
        # Longer than the turn needs to notice that its access ended.
        await asyncio.sleep(6)
        [row] = await chat.messages_to_agent()
        assert (row.state, row.error_code) == ("waiting", None)
    gate.opened.set()
    assert (await chat.idle()).status == "completed"
    assert await chat.said("assistant") == ["In the shade."]
    assert len(services.model.about("Where do ferns grow?")) == 1


@both_databases
async def test_a_restart_of_the_project_ends_no_turn(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fast_takeover(monkeypatch)
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    gates = [Gate(), Gate()]

    async def answer(request: ModelRequest) -> AsyncIterator[Chunk]:
        # The one that asks first belongs to the process that ends.
        gate = gates[len(services.model.about("Where do ferns grow?")) - 1]
        await gate.wait()
        yield say("In the shade.")

    services.model.answer = answer
    chat = await Chat.start(bob.home, await agent_of(member, garden.alice))
    await chat.send("Where do ferns grow?")
    await gates[0].until_reached()
    [before] = await chat.messages_to_agent()

    async def meanwhile() -> None:
        """Let bob's instance find nobody there."""

        async def looked() -> bool:
            [row] = await chat.messages_to_agent()
            return row.version > before.version

        await soon(looked)

    await garden.alice.home.restart(meanwhile)
    await gates[1].until_reached()
    # Longer than A takes to notice that somebody lost the access, and K its turn.
    await asyncio.sleep(12)
    [row] = await chat.messages_to_agent()
    assert (row.state, row.error_code) == ("waiting", None)
    gates[1].opened.set()
    assert (await chat.idle()).status == "completed"
    assert await chat.said("assistant") == ["In the shade."]
    # It was one message and one task, although two processes worked on it.
    async with garden.app.state.session_factory() as session:
        [task] = await session.scalars(select(A2ATaskRow))
    assert (task.state, task.task_id) == ("completed", row.remote_task_id)


@both_databases
@pytest.mark.parametrize("end", ["consent", "assignment"])
async def test_an_answer_that_is_taken_is_before_the_end_of_the_access(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    """Between the check and the commit nobody can end it, so no answer comes after the end."""
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.dora, remote=True)
    services.model.answer = lambda request: (
        [say("On Sunday then.")]
        if request.tool_results
        else [call("request_user_input", questions=QUESTIONS)]
    )
    chat = await Chat.start(bob.home, await agent_of(member, garden.dora))
    await chat.send("Plan a walk.")
    question = await one_question(chat)
    ending: list[asyncio.Task[Any]] = []
    ended_before_the_commit: list[bool] = []
    agents = garden.app.state.remote_agents
    authorize = agents.authorize_again

    async def end_access() -> None:
        if end == "consent":
            path = f"/agents/{garden.dora.agent_id}/projects/{garden.project_id}"
            await garden.dora.ask("PATCH", path, json={"shared_with_remote_members": False})
        else:
            path = f"/projects/{garden.project_id}/agents/{garden.dora.agent_id}"
            await garden.alice.ask("DELETE", path)

    looks = 0

    async def checked(*arguments: Any, lock: bool = False) -> Any:
        nonlocal looks
        access = await authorize(*arguments, lock=lock)
        looks += lock
        # The first look is for the claim, and the second one is where the answer is stored.
        if lock and looks == 2:
            ending.append(asyncio.create_task(end_access()))
            await asyncio.wait(ending, timeout=1.5)
            ended_before_the_commit.append(ending[0].done())
        return access

    monkeypatch.setattr(agents, "authorize_again", checked)
    await reply(chat, question, "Sunday")
    await chat.idle()
    await ending[0]
    assert ended_before_the_commit == [False]
    async with garden.app.state.session_factory() as session:
        [asked] = await session.scalars(
            select(NotificationRow).where(NotificationRow.notification_type == "agent_question")
        )
    # It was in time, so it counts, whether or not the agent could still read it.
    assert asked.status == "resolved" and asked.resolution["answered_by"]
    assert (await member.ask())["agents"] == []


# --- The person's own agents ---


class Script:
    """Lets somebody's own agent use one tool in a turn, and says what it got."""

    def __init__(self, services: Services) -> None:  # noqa: F811
        self._services = services
        services.model.answer = self._answer
        self._next: tuple[str, dict[str, Any]] | None = None

    def _answer(self, request: ModelRequest) -> list[Chunk]:
        if self._next is None or request.tool_results:
            return [say("Done.")]
        name, arguments = self._next
        if name in request.tools:
            return [call(name, **arguments)]
        return [call("call_tool", tool=name, arguments=arguments)]

    async def use(self, chat: OwnChat, name: str, /, **arguments: Any) -> str:
        self._next = (name, arguments)
        before = len(self._services.model.requests)
        await chat.send(f"Use {name}")
        self._next = None
        results = [
            result
            for request in self._services.model.requests[before:]
            for result in request.tool_results
        ]
        assert results, name
        return results[-1]


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_persons_own_agent_does_what_the_page_offers(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
) -> None:
    garden, bob, _ = people
    member = await join(garden, bob)
    await garden.assign(garden.alice)
    async with bob.home.app.state.session_factory() as session:
        await equip(session, bob)
        await session.commit()
    chat = await OwnChat.start(bob, bob.agent_id)
    script = Script(services)
    project = member.project_id

    listed = await script.use(chat, "list_projects")
    assert project in listed and garden.alice.home.origin.removeprefix("https://") in listed
    detail = await script.use(chat, "get_project", project_id=project)
    assert "Alice's gardener" in detail and garden.dora.handle in detail
    members = await script.use(chat, "list_project_grants", project_id=project)
    assert bob.handle in members
    chats = await script.use(chat, "list_project_conversations", project_id=project)
    reference = f"{project}-{garden.shared['chat']}"
    assert reference in chats
    read = await script.use(chat, "read_conversation_messages", conversation_id=reference)
    assert QUESTION in read
    found = await script.use(chat, "search_conversations", q="plant beans", project_id=project)
    assert reference in found
    tasks = await script.use(chat, "list_project_tasks", project_id=project)
    task = f"{project}-{garden.shared['task']}"
    assert task in tasks
    shown = await script.use(chat, "get_task", task_id=task)
    assert "Do this: Order seeds" in shown
    documents = await script.use(chat, "artifact_list_recent", project_id=project)
    plan = f"fed_{project}-{garden.shared['document']}"
    assert plan in documents and "Bed plan" in documents
    assert "Bed plan" not in await script.use(
        chat, "artifact_search", project_id=project, query="seeds"
    )
    content = await script.use(chat, "artifact_read", artifact_id=plan)
    # The text of a Rich document, as for one of this instance.
    assert "Harvest report" in content
    everything = "".join(
        [listed, detail, members, chats, read, found, tasks, shown, documents, content]
    )
    assert SECRET not in everything and "@example.com" not in everything

    # What belongs to the person's instance does not go into the project.
    refused = await script.use(
        chat,
        "set_conversation_project",
        project_id=project,
        visibility="project",
        conversation_id=chat.id,
    )
    assert "stay on this Cognis instance" in refused
    own = await OwnChat.start(bob, await agent_of(member, garden.alice))
    await own.send("Hello")
    done = await script.use(
        chat,
        "set_conversation_project",
        project_id=project,
        visibility="private",
        conversation_id=own.id,
    )
    assert json.loads(done[done.index("{") : done.rindex("}") + 1])["visibility"] == "private"
    mine = [item for item in (await titles(member)).values() if item["is_mine"]]
    assert [item["visibility"] for item in mine] == ["private"]

    # It calls an agent of the project, with nothing but the message.
    called = await script.use(
        chat,
        "agent_conversation_create",
        agent_id=await agent_of(member, garden.alice),
        initial_message="What grows in the shade?",
        title="Shade",
    )
    assert '"error"' not in called, called

    async def asked() -> bool:
        return bool(
            [
                request
                for request in services.model.about("What grows in the shade?")
                if "Beans and *kale*" in request.text
            ]
        )

    await soon(asked)
    left = await script.use(chat, "leave_project", project_id=project)
    assert '"ok": true' in left.lower() or '"ok":true' in left.lower()

    async def gone() -> bool:
        return await projects_of(bob) == []

    await eventually(gone)
