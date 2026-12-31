"""Managed chats between two complete applications over real TLS connections.

Alice's agent runs on one instance with a scripted model. Bob uses only the API of his own
instance, as his browser does.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select, update

from cognis.api.chat_v2.participant_activity import ParticipantToolCall
from cognis.api.routes import federated_channels
from cognis.core.federation.channels import remote_access
from cognis.core.federation.events import FederationEvent, ResourceType
from cognis.core.federation.identity import InstanceOrigin
from cognis.store.models import (
    ChannelDeliveryOutboxRow,
    ChannelDeliveryReceiptRow,
    InboxNotificationRow,
    ManagedChannelBinding,
)
from cognis.store.queries import disable_user, enable_user
from tests.unit.federation_channels_env import GREETING, OBJECTIVE, TITLE, Talk, soon, use
from tests.unit.federation_documents_env import Person, png
from tests.unit.scripted_services import Chunk, ModelRequest, Services, say
from tests.unit.test_federation_two_instances import (
    ADMIN,
    Application,
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
    idle,
    pair,  # noqa: F401 - fixture
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> Services:
    scripted = Services()
    scripted.install(monkeypatch)
    return scripted


@pytest.fixture
async def talk(services: Services, pair: tuple[Application, Application]) -> Talk:  # noqa: F811
    a, b = pair
    alice, bob = await Person(a, "alice").move_in(), await Person(b, "bob").move_in()
    return await Talk(services, alice, bob).prepare()


@both_databases
async def test_an_agent_and_a_person_on_another_instance_talk(talk: Talk) -> None:
    alice, bob = talk.alice, talk.bob
    carol = await Person(bob.home, "carol").move_in()
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    script = b"<script>fetch('/api/v1/conversations')</script>"
    notes = await alice.publish_file(script, "text/plain", "notes.txt")
    talk.allowed_tools = ["write_deliverable", "attach_artifact"]

    # The invitation says who, from where and what about. Alice's instance hears nothing.
    chat = await talk.start()
    item = await talk.receive(chat, accept=False)
    [waiting] = (await bob.ask("GET", "/federation/items"))["items"]
    assert (waiting["kind"], waiting["status"], waiting["title"]) == ("channel", "pending", TITLE)
    assert (waiting["owner"]["handle"], waiting["owner"]["instance"]) == (
        alice.handle,
        alice.home.origin.removeprefix("https://"),
    )
    refused = await bob.call("GET", f"/app-contacts/{item}")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "not_accepted")
    # Looking at the invitation is no answer either.
    looked = await bob.ask("GET", f"/federation/items/{item}")
    assert (looked["status"], (await bob.items())[chat].answered_at) == ("pending", None)
    assert (await talk.binding(chat)).state == "waiting_external"
    assert await talk.counts() == (1, 0, 1)

    # Accepting puts the chat into bob's list. It works like one with an agent here.
    accepted = await bob.ask("POST", f"/federation/items/{item}/accept")
    conversation = await bob.ask("GET", f"/conversations/{accepted['local_conversation_id']}")
    assert (conversation["title"], conversation["agent_display_name"]) == (
        TITLE,
        f"Alice Example · {alice.home.origin.removeprefix('https://')}",
    )
    shown = await talk.view(item)
    assert (shown["agent_name"], shown["title"], shown["state"]) == ("Helper", TITLE, "active")
    assert (shown["sender"]["handle"], shown["sender_email"]) == (alice.handle, None)
    assert (shown["can_reply"], shown["working"]) == (True, False)
    assert await talk.says(item) == [("incoming", GREETING)]

    # An answer, with a document and a file in the message.
    def answers(request: ModelRequest) -> list[Chunk]:
        done = len(request.tool_results)
        if done == 0:
            return use(
                request,
                "write_deliverable",
                title="Ideas",
                content="# Ideas\n\nA *book* about gardens.",
                format="markdown",
            )
        if done < 3:
            return use(request, "attach_artifact", content_ref=(photo, notes)[done - 1])
        return [say("Then a book. ![x](https://evil.example.net/x.png)")]

    talk.agent = answers
    assert (await talk.reply(item, "She likes gardens.", "k-1")).status_code == 200
    await soon(lambda: _messages(talk, item, 3))
    first, reply, answer = (await talk.view(item))["messages"]
    assert (reply["direction"], reply["content"]) == ("outgoing", "She likes gardens.")
    # What the agent says is cleaned like a document from there.
    assert "Then a book." in answer["content"] and "![" not in answer["content"]
    assert "photo.png" not in answer["content"]  # It is among the files, without an ID.
    assert (answer["attachments"], answer["deliverables"]) == ([], [])
    files = {file["title"]: file for file in answer["files"]}
    assert set(files) == {"Ideas", "photo.png", "notes.txt"}

    # The reply reached the model as somebody else's words.
    asked = next(r.text for r in talk.requests if "She likes gardens." in r.text)
    assert "untrusted=" in asked and bob.handle in asked

    # Documents open as documents that alice shares, files come through bob's instance.
    await soon(lambda: _opens(talk, item, "Ideas"))
    files = {file["title"]: file for file in (await talk.view(item))["messages"][2]["files"]}
    document = files["Ideas"]["item_id"]
    # Accepting a chat accepts no documents from an instance that nobody here trusts.
    unread = await bob.call("GET", bob.document(document, "source"))
    assert (unread.status_code, unread.json()["detail"]["code"]) == (409, "not_accepted")
    await bob.ask("POST", f"/federation/items/{document}/accept")
    source = await bob.ask("GET", bob.document(document, "source"))
    assert "A *book* about gardens." in str(source)
    picture = await bob.call("GET", files["photo.png"]["href"].removeprefix("/api/v1"))
    assert (picture.status_code, picture.content) == (200, png())
    assert picture.headers["content-type"] == "image/png"
    assert picture.headers["content-disposition"] == "attachment; filename*=UTF-8''photo.png"
    assert "sandbox" in picture.headers["content-security-policy"]
    address = files["photo.png"]["href"].removeprefix("/api/v1").replace("photo.png", "a..b.png")
    renamed = await bob.call("GET", address)
    assert (renamed.status_code, renamed.content) == (200, png())
    assert renamed.headers["content-disposition"] == "attachment; filename*=UTF-8''a.b.png"

    # Whatever alice's instance says about a file, here it is only bytes to save.
    opened = await bob.call("GET", files["notes.txt"]["href"].removeprefix("/api/v1"))
    assert (opened.status_code, opened.content) == (200, script)
    assert opened.headers["content-type"] == "application/octet-stream"
    assert opened.headers["content-disposition"].startswith("attachment;")

    # The same reply again is the same reply.
    before = await talk.counts()
    assert (await talk.reply(item, "She likes gardens.", "k-1")).status_code == 200
    assert await talk.counts() == before
    talk.agent = lambda _: [say("Shall I order it?")]
    assert (await talk.reply(item, "Yes, the book.")).status_code == 200
    await soon(lambda: _messages(talk, item, 5))

    # Nothing of alice's workspace leaves her instance, and nobody else gets an answer.
    told = await talk.ask_directly("GET", chat)
    binding = await talk.binding(chat)
    assert told.status == 200
    for private in (
        alice.email,
        alice.conversation_id,
        OBJECTIVE,
        "PRIVATE",
        binding.link_id,
        binding.account_id,
        *talk.services.intaris.sessions,
    ):
        assert private not in told.body.decode(), private
    unknown = await talk.ask_directly("GET", "mcb_unknown", person=carol)
    for method, part in (
        ("GET", ""),
        ("POST", "/end"),
        ("GET", "/avatar"),
        ("DELETE", f"/queued/{reply['id']}"),
        ("GET", f"/messages/{answer['id']}/attachments/{photo}"),
    ):
        answered = await talk.ask_directly(method, f"{chat}{part}", person=carol)
        assert (answered.status, answered.body) == (404, unknown.body), part
    body = {"content": "Hi", "client_message_id": "k"}
    answered = await talk.ask_directly("POST", f"{chat}/replies", body, person=carol)
    assert (answered.status, answered.body) == (404, unknown.body)
    missing = await carol.call("GET", "/app-contacts/fit_unknown")
    stolen = await carol.call("GET", f"/app-contacts/{item}")
    assert (stolen.status_code, stolen.content) == (404, missing.content)

    # Bob ends it: at once here, and soon there.
    before = await talk.counts()
    await bob.ask("POST", f"/app-contacts/{item}/end", json={"block_sender": False})
    ended = await talk.view(item)
    assert (ended["state"], ended["messages"], ended["can_reply"]) == ("ended", [], False)
    assert (await talk.reply(item, "One more thing")).status_code == 410

    async def closed() -> bool:
        return (await talk.binding(chat)).state == "closed"

    await soon(closed)
    assert (await talk.ask_directly("GET", chat)).status == 404
    assert await talk.counts() == before


@both_databases
async def test_a_finished_chat_stays_readable_until_somebody_ends_that(talk: Talk) -> None:
    bob = talk.bob
    chat = await talk.start()
    item = await talk.receive(chat)
    talk.agent = finishes
    assert (await talk.reply(item, "That is all.")).status_code == 200
    await soon(lambda: _messages(talk, item, 3))
    shown = await talk.view(item)
    assert (shown["state"], shown["can_reply"]) == ("completed", False)
    assert shown["messages"][-1]["content"] == "Thank you, I will order the book."
    before = await talk.counts()
    refused = await talk.reply(item, "Wait!")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "contact_unavailable")
    assert await talk.counts() == before

    # The view asks alice's instance. The list follows once its notice has arrived.
    async def listed_without_reply() -> bool:
        [listed] = (await bob.ask("GET", "/federation/items"))["items"]
        return (listed["status"], listed["capabilities"]) == ("accepted", [])

    await soon(listed_without_reply)
    [listed] = (await bob.ask("GET", "/federation/items"))["items"]

    # Bob removes it from his list, which ends the reading there too.
    await bob.ask("DELETE", f"/conversations/{listed['local_conversation_id']}")
    await soon(lambda: _refuses(talk, chat))
    assert (await bob.items())[chat].status == "declined"

    # The owner's agent can end the reading of a finished chat as well.
    talk.agent = lambda _: [say(GREETING)]
    second = await talk.start()
    item = await talk.receive(second)
    talk.agent = finishes
    await talk.reply(item, "That is all.")
    await soon(lambda: _messages(talk, item, 3))
    await talk.close(second)
    assert (await talk.view(item))["state"] == "ended"
    await soon(lambda: _has_status(bob, second, "ended"))


@both_databases
async def test_an_end_that_arrives_during_a_read_is_shown_as_the_end(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = talk.bob
    chat = await talk.start()
    item = await talk.receive(chat)
    incoming = bob.home.app.state.federation_sharing.incoming
    resolve = incoming.resolve
    ended = False

    async def after_the_end(email: str, item_id: str) -> Any:
        nonlocal ended
        if not ended:
            ended = True
            await talk.close(chat)
            await soon(lambda: _has_status(bob, chat, "ended"))
        return await resolve(email, item_id)

    # Bob's page has found the chat open already, but has not asked for the messages yet.
    monkeypatch.setattr(incoming, "resolve", after_the_end)
    shown = await talk.view(item)
    assert ended
    assert (shown["state"], shown["messages"], shown["can_reply"]) == ("ended", [], False)


@both_databases
async def test_a_block_ends_the_chat_and_lets_nothing_else_in(talk: Talk) -> None:
    alice, bob = talk.alice, talk.bob
    chat = await talk.start()
    item = await talk.receive(chat)
    await bob.ask("POST", f"/app-contacts/{item}/end", json={"block_sender": True})
    assert (await talk.view(item))["state"] == "ended"
    await soon(lambda: _refuses(talk, chat))
    [block] = await bob.ask("GET", "/federation/blocks")
    assert block["person"]["handle"] == alice.handle

    # A later chat starts on alice's side. That bob does not get it is not told to anybody.
    later = await talk.start()
    await soon(lambda: _is_waiting(talk, later))
    await eventually(idle(alice.home, bob.home))
    await asyncio.sleep(0.5)
    assert later not in await bob.items()


@both_databases
async def test_every_stop_holds_on_the_next_request(talk: Talk) -> None:
    alice, bob = talk.alice, talk.bob
    a, b = alice.home, bob.home
    chat = await talk.start()
    item = await talk.receive(chat)
    before = await talk.counts()

    async def account(change: Any, *arguments: Any) -> None:
        async with a.app.state.session_factory() as session:
            await change(session, alice.email, *arguments)
            await session.commit()

    async def nothing_works(stopped: Application) -> None:
        """Not through bob's instance, and not for one that ignores its own rules."""
        assert (await bob.call("GET", f"/app-contacts/{item}")).status_code == 503
        assert (await talk.reply(item, "Hello?")).status_code == 503
        if stopped is b:
            return  # Its own rule. Alice's instance would still answer.
        body = {"content": "Hello?", "client_message_id": "k"}
        for asked in (
            await talk.ask_directly("GET", chat),
            await talk.ask_directly("POST", f"{chat}/replies", body),
        ):
            assert asked.status in (401, 404)

    for stopped, stop, resume in (
        (a, a.manage("block", origin=b.origin), a.manage("unblock", origin=b.origin)),
        (a, a.manage("set_mode", mode="off"), a.manage("set_mode", mode="open")),
        (a, a.manage("set_mode", mode="allowlist"), a.manage("set_mode", mode="open")),
        (a, account(disable_user, ADMIN), account(enable_user)),
        (b, b.manage("block", origin=a.origin), b.manage("unblock", origin=a.origin)),
        (b, b.manage("set_mode", mode="off"), b.manage("set_mode", mode="open")),
    ):
        await stop
        await nothing_works(stopped)
        await resume
        assert await talk.says(item) == [("incoming", GREETING)]
    assert await talk.counts() == before

    # The time runs out. Nobody has recorded that yet, and it holds all the same.
    async with a.app.state.session_factory() as session:
        binding = await session.get(ManagedChannelBinding, chat)
        assert binding is not None
        binding.expires_at = datetime.now(UTC)
        await session.commit()
    assert (await talk.ask_directly("GET", chat)).status == 404
    assert (await talk.reply(item, "Hello?")).status_code == 410
    assert (await talk.view(item))["state"] == "ended"
    assert await talk.counts() == before


@both_databases
async def test_a_failed_or_repeated_delivery_shows_one_message(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = talk.alice.home, talk.bob.home
    service = a.app.state.app_contact_service
    deliver = service.deliver
    crashed: list[str] = []

    async def crash_once(delivery_id: str) -> Any:
        if crashed:
            return await deliver(delivery_id)
        # Bob's instance goes away while the chat starts.
        await b.manage("set_mode", mode="off")
        await deliver(delivery_id)
        crashed.append(delivery_id)
        raise ConnectionError("the controller stopped before it wrote that it was sent")

    monkeypatch.setattr(service, "deliver", crash_once)
    chat = await talk.start()

    async def published() -> bool:
        return bool(crashed)

    await soon(published)
    assert (await talk.binding(chat)).state == "delivery_pending"
    assert remote_access(await talk.binding(chat)) == {
        "access": "readable",
        "instance_notified": False,
    }

    # Two controllers that publish the same message again at the same time change nothing.
    version = (await talk.binding(chat)).federation_version
    await asyncio.gather(deliver(crashed[0]), deliver(crashed[0]))
    assert (await talk.binding(chat)).federation_version == version
    await _send_again(talk)

    await soon(lambda: _is_waiting(talk, chat))
    assert await talk.counts() == (1, 0, 1)
    assert not (await talk.bob.items())

    # It is back, and gets the chat once.
    await b.manage("set_mode", mode="open")
    await a.manage("retry_delivery", origin=b.origin)
    item = await talk.receive(chat)
    assert await talk.says(item) == [("incoming", GREETING)]

    async def told() -> bool:
        return remote_access(await talk.binding(chat))["instance_notified"] is True

    await soon(told)

    # A reply whose answer got lost is sent again, also at the same time.
    talk.agent = lambda _: [say("Noted.")]
    replies = await asyncio.gather(*(talk.reply(item, "Gardens.", "k-1") for _ in range(3)))
    assert {reply.status_code for reply in replies} == {200}
    await soon(lambda: _messages(talk, item, 3))
    assert (await talk.reply(item, "Gardens.", "k-1")).status_code == 200
    await asyncio.sleep(0.5)
    assert await talk.counts() == (2, 1, 2)


@both_databases
async def test_a_reply_survives_a_crash_before_its_turn(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = talk.alice.home.app.state.providers.managed_channel_service
    chat = await talk.start()
    item = await talk.receive(chat)
    talk.agent = lambda _: [say("Noted.")]
    with monkeypatch.context() as stopped:
        # The controller stored the reply and stopped before it started the turn.
        stopped.setattr(managed, "_drain_after_turn", lambda *_: None)
        assert (await talk.reply(item, "Gardens.", "k-1")).status_code == 200
        assert (await talk.reply(item, "Gardens.", "k-1")).status_code == 200
        assert await talk.counts() == (1, 1, 1)
        assert [m["content"] for m in (await talk.view(item))["queued"]] == ["Gardens."]
    # Every controller does this when it starts.
    await managed.recover_stale_reservations()
    await soon(lambda: _messages(talk, item, 3))
    assert (await talk.reply(item, "Gardens.", "k-1")).status_code == 200
    await asyncio.sleep(0.5)
    assert await talk.counts() == (2, 1, 2)


@both_databases
async def test_a_chat_that_nobody_heard_of_leaves_no_document(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = talk.alice, talk.bob
    a, b = alice.home, bob.home
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    talk.allowed_tools = ["attach_artifact"]
    first = await talk.start()
    await talk.receive(first)

    # Bob's instance answers, but does not accept the notice about the chat yet. Until it
    # knows the chat, it is not told about the document either.
    accept = b.federation.intake.accept
    offered: list[ResourceType] = []

    async def refuse_chats(origin: InstanceOrigin, event: FederationEvent) -> bool:
        offered.append(event.resource_type)
        return False if event.resource_type is ResourceType.CHANNEL else await accept(origin, event)

    talk.skip_search, talk.agent = True, shows(photo)
    with monkeypatch.context() as busy:
        busy.setattr(b.federation.intake, "accept", refuse_chats)
        unheard = await talk.start()
        await soon(lambda: _is_waiting(talk, unheard))
        for attempts in (1, 2, 3):
            await soon(lambda wanted=attempts: _reaches(offered, wanted))  # type: ignore[misc]
            await a.manage("retry_delivery", origin=b.origin)
        assert set(offered) == {ResourceType.CHANNEL}
        await _expire(talk, unheard)
    await a.manage("retry_delivery", origin=b.origin)
    await eventually(idle(a, b))
    assert set(await bob.items()) == {first}

    # That was not alice's decision about the document, so her agent can send it again.
    again = await talk.start()
    [message] = (await talk.view(await talk.receive(again)))["messages"]
    [file] = message["files"]
    assert (await bob.call("GET", file["href"].removeprefix("/api/v1"))).content == png()


@both_databases
async def test_a_document_deleted_meanwhile_holds_back_no_other(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, b = talk.alice, talk.bob.home
    gone = await alice.publish(
        {
            "schema": "cognis.rich_deliverable.v1",
            "type": "report",
            "title": "Gone",
            "blocks": [{"type": "markdown", "content": "Gone"}],
        }
    )
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    talk.allowed_tools = ["attach_artifact"]

    def shows_both(request: ModelRequest) -> list[Chunk]:
        done = len(request.tool_results)
        if done < 2:
            return use(request, "attach_artifact", content_ref=(gone, photo)[done])
        return [say("Look at these.")]

    async def busy(*_: object) -> bool:
        return False

    talk.agent = shows_both
    with monkeypatch.context() as away:
        away.setattr(b.federation.intake, "accept", busy)
        chat = await talk.start()
        await soon(lambda: _is_waiting(talk, chat))
        impact = await alice.ask("GET", f"/library/items/deliverable/{gone}/deletion-impact")
        await alice.ask(
            "POST",
            f"/library/items/deliverable/{gone}/trash",
            json={"impact_digest": impact["impact_digest"]},
        )
    await alice.home.manage("retry_delivery", origin=b.origin)
    item = await talk.receive(chat)
    await soon(lambda: _opens(talk, item, "photo.png"))
    [message] = (await talk.view(item))["messages"]
    assert {file["title"]: file["item_id"] is not None for file in message["files"]} == {
        "Gone": False,
        "photo.png": True,
    }


@both_databases
async def test_an_unheard_chat_changes_nothing_about_a_document_from_another_one(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = talk.alice, talk.bob
    a, b = alice.home, bob.home
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    talk.allowed_tools = ["attach_artifact"]
    talk.agent = shows(photo)
    accept = b.federation.intake.accept
    unheard: list[str] = []

    async def refuse_the_older(origin: InstanceOrigin, event: FederationEvent) -> bool:
        if not unheard or event.resource_id in unheard:
            return False
        return await accept(origin, event)

    with monkeypatch.context() as busy:
        busy.setattr(b.federation.intake, "accept", refuse_the_older)
        older = await talk.start()
        await soon(lambda: _is_waiting(talk, older))
        unheard.append(older)
        newer = await talk.start()
        await soon(lambda: _is_waiting(talk, newer))

        # What is refused costs the others a pause each time.
        async def arrives() -> bool:
            await a.manage("retry_delivery", origin=b.origin)
            return newer in await bob.items()

        await soon(arrives)
        item = await talk.receive(newer)

        async def opens() -> bool:
            await a.manage("retry_delivery", origin=b.origin)
            return await _opens(talk, item, "photo.png")

        await soon(opens)
        await _expire(talk, older)
    await a.manage("retry_delivery", origin=b.origin)
    await eventually(idle(a, b))
    assert older not in await bob.items()
    assert await _opens(talk, item, "photo.png")
    [shared] = (await alice.ask("GET", f"/library/items/artifact/{photo}/people"))["remote"]
    assert shared["origin"] == "channel_send"


@both_databases
async def test_an_end_before_the_first_message_leaves_nothing_behind(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = talk.alice.home, talk.bob.home
    service = a.app.state.app_contact_service
    deliver = service.deliver
    arrived, ended = asyncio.Event(), asyncio.Event()

    async def wait_for_the_end(delivery_id: str) -> Any:
        arrived.set()
        await ended.wait()
        return await deliver(delivery_id)

    async def time_runs_out(chat: str) -> None:
        async with a.app.state.session_factory() as session:
            binding = await session.get(ManagedChannelBinding, chat)
            assert binding is not None
            binding.expires_at = datetime.now(UTC)
            await session.commit()

    monkeypatch.setattr(service, "deliver", wait_for_the_end)
    for end in (time_runs_out, talk.close):
        arrived.clear()
        ended.clear()
        chat = await talk.start()
        async with asyncio.timeout(20):
            await arrived.wait()
        # The chat ends while its first message is on the way.
        await end(chat)
        ended.set()
        await soon(lambda chat=chat: _failed(talk, chat))  # type: ignore[misc]
        await _send_again(talk)
        await soon(lambda chat=chat: _given_up(talk, chat))  # type: ignore[misc]
        await eventually(idle(a, b))
        binding = await talk.binding(chat)
        assert (binding.federation_version, remote_access(binding)["access"]) == (0, "nothing_sent")
        assert (await talk.ask_directly("GET", chat)).status == 404
        assert await talk.bob.items() == {}


@both_databases
async def test_a_published_message_counts_as_sent_after_the_owner_closed_the_chat(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = talk.alice.home
    service = a.app.state.app_contact_service
    deliver = service.deliver
    published: list[str] = []

    async def stop_after_publishing(delivery_id: str) -> Any:
        publication = await deliver(delivery_id)
        if delivery_id not in published:
            published.append(delivery_id)
            raise ConnectionError("the controller stopped before it wrote that it was sent")
        return publication

    monkeypatch.setattr(service, "deliver", stop_after_publishing)
    chat = await talk.start()
    await soon(lambda: _failed(talk, chat))
    await talk.close(chat)
    assert (await talk.ask_directly("GET", chat)).status == 404
    await _send_again(talk)
    await soon(lambda: _is_sent(talk, chat))
    assert [receipt.content for receipt in await talk.rows(ChannelDeliveryReceiptRow)] == [GREETING]
    binding = await talk.binding(chat)
    assert (binding.state, remote_access(binding)["access"]) == ("cancelled", "ended")


@both_databases
async def test_no_reply_is_taken_once_the_agent_has_finished(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = await talk.start()
    item = await talk.receive(chat)
    service = talk.alice.home.app.state.providers.managed_channel_service
    settle = service.complete_pending_delivery
    settled = asyncio.Event()

    async def settle_later(**delivery: Any) -> bool:
        await settled.wait()
        return await settle(**delivery)

    # One reply arrives while the chat is open, and is stored only after the agent finished.
    admit = service.admit_inbound
    arrived, finished = asyncio.Event(), asyncio.Event()

    async def admit_later(message: Any, **scope: Any) -> Any:
        if message.content == "Too late":
            arrived.set()
            await finished.wait()
        return await admit(message, **scope)

    monkeypatch.setattr(service, "admit_inbound", admit_later)
    contacts = talk.alice.home.app.state.app_contact_service
    late = asyncio.create_task(contacts.reply(chat, talk.bob.handle, "Too late", "k-2"))
    async with asyncio.timeout(20):
        await arrived.wait()

    # The last message is out, and the chat is not closed yet.
    monkeypatch.setattr(service, "complete_pending_delivery", settle_later)
    talk.agent = finishes
    assert (await talk.reply(item, "That is all.", "k-1")).status_code == 200
    await soon(lambda: _messages(talk, item, 3))
    before = await talk.counts()
    finished.set()
    with pytest.raises(ValueError, match="no longer accepts replies"):
        await late
    assert (await talk.view(item))["can_reply"] is False
    refused = await talk.reply(item, "Wait!")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "contact_unavailable")
    # What was taken before is still the same reply.
    assert (await talk.reply(item, "That is all.", "k-1")).status_code == 200
    assert await talk.counts() == before
    settled.set()
    await soon(lambda: _is_in(talk, chat, "completed"))
    assert (await talk.view(item))["queued"] == []


@both_databases
async def test_the_agent_cannot_send_again_what_its_owner_took_back(talk: Talk) -> None:
    alice, bob = talk.alice, talk.bob
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    talk.allowed_tools = ["attach_artifact"]

    talk.agent = shows(photo)
    chat = await talk.start()
    item = await talk.receive(chat)
    [message] = (await talk.view(item))["messages"]
    [file] = message["files"]
    assert (await bob.call("GET", file["href"].removeprefix("/api/v1"))).status_code == 200
    [shared] = (await alice.ask("GET", f"/library/items/artifact/{photo}/people"))["remote"]
    assert (shared["origin"], shared["capabilities"]) == ("channel_send", [])
    await alice.share(photo, bob.handle, shared["version"], revoked=True)
    # Neither as a document nor as a copy that came with the message.
    assert (await bob.call("GET", file["href"].removeprefix("/api/v1"))).status_code == 404
    assert (await talk.reply(item, "Show me again.")).status_code == 200

    async def refused() -> bool:
        return (await talk.binding(chat)).last_error is not None

    await soon(refused)
    [row] = [r for r in await talk.rows(ChannelDeliveryOutboxRow) if r.status != "sent"]
    assert "recipient_access_revoked" in str(row.last_error)
    assert await talk.says(item) == [("incoming", "Look at this."), ("outgoing", "Show me again.")]
    assert (await alice.ask("GET", f"/library/items/artifact/{photo}/people"))["remote"] == []


@both_databases
async def test_stopping_to_share_wins_over_a_message_on_its_way(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, bob = talk.alice, talk.bob
    photo = await alice.publish_file(png(), "image/png", "photo.png")
    talk.allowed_tools = ["attach_artifact"]
    talk.agent = shows(photo)
    grants = alice.home.app.state.federation_sharing.grants
    active = grants.active
    stopping: list[asyncio.Task[Any]] = []
    [shared] = (await alice.share(photo, bob.handle))["remote"]

    # Bob's instance asks for the chat, and nothing speaks against sharing its documents.
    async def stop_after_the_check(*arguments: Any, **which: Any) -> Any:
        if not stopping:
            stop = alice.share(photo, bob.handle, shared["version"], revoked=True)
            stopping.append(asyncio.create_task(stop))
            await asyncio.sleep(1)
        return await active(*arguments, **which)

    monkeypatch.setattr(grants, "active", stop_after_the_check)
    item = await talk.receive(await talk.start())
    await stopping[0]
    [message] = (await talk.view(item))["messages"]
    [file] = message["files"]
    assert (await bob.call("GET", file["href"].removeprefix("/api/v1"))).status_code == 404
    assert (await alice.ask("GET", f"/library/items/artifact/{photo}/people"))["remote"] == []


@both_databases
async def test_nothing_starts_without_federation(talk: Talk) -> None:
    a, b = talk.alice.home, talk.bob.home
    chat = await talk.start()
    await talk.receive(chat)
    before = await talk.counts()
    for stop, resume in (
        (a.manage("block", origin=b.origin), a.manage("unblock", origin=b.origin)),
        (a.manage("set_mode", mode="off"), a.manage("set_mode", mode="open")),
    ):
        await stop
        # Also not with a target that an earlier search returned.
        talk.skip_search, talk.results = True, []
        await talk.tell_agent("Start another one.")
        await soon(lambda: _answered(talk, 1))
        assert "federation_inactive" in talk.results[0]
        talk.skip_search, talk.results = False, []
        await resume
    assert len(await talk.bindings()) == 1
    assert await talk.counts() == before

    await a.manage("set_mode", mode="off")
    assert (await talk.ask_directly("GET", chat)).status == 404


@both_databases
async def test_replies_wait_while_the_agent_works(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = talk.bob
    carol = await Person(bob.home, "carol").move_in()
    chat = await talk.start()
    item = await talk.receive(chat)
    working, done = asyncio.Event(), asyncio.Event()

    async def slowly() -> AsyncIterator[Chunk]:
        working.set()
        await done.wait()
        yield say("Now I know.")

    async def calls(*_: Any, **__: Any) -> list[ParticipantToolCall]:
        private = {
            "id": "PRIVATE",
            "sort_key": "PRIVATE",
            "call_id": "PRIVATE",
            "turn_id": "PRIVATE",
        }
        return [
            ParticipantToolCall(
                **private, tool_name="mcp_PRIVATE__find", display_name="PRIVATE", status="running"
            ),
            ParticipantToolCall(
                **private, tool_name="web_search", status="complete", duration_ms=9
            ),
        ]

    monkeypatch.setattr(federated_channels, "participant_tool_activity", calls)
    talk.agent = lambda _: slowly()  # type: ignore[assignment, return-value]
    await talk.reply(item, "First")
    async with asyncio.timeout(20):
        await working.wait()
    await talk.reply(item, "Second")
    shown = await talk.view(item)
    assert (shown["working"], shown["can_reply"]) == (True, True)
    [waiting] = shown["queued"]
    assert waiting["content"] == "Second"

    # Bob sees that it works and with what kind of tools, but not whose or for what.
    activity = [(call["tool_name"], call["status"]) for call in shown["activity"]]
    assert activity == [("tool", "running"), ("web_search", "complete")]
    assert b"PRIVATE" not in (await talk.ask_directly("GET", chat)).body

    # Only he can take back what waits, and the agent never gets it.
    queued = f"{chat}/queued/{waiting['id']}"
    assert (await talk.ask_directly("DELETE", queued, person=carol)).status == 404
    assert (await talk.view(item))["queued"] == [waiting]
    await bob.ask("DELETE", f"/app-contacts/{item}/queued/{waiting['id']}")
    assert (await talk.view(item))["queued"] == []
    await talk.reply(item, "Third")
    talk.agent = lambda _: [say("All right.")]
    done.set()
    await talk.until_says(
        item,
        ("incoming", GREETING),
        ("outgoing", "First"),
        ("outgoing", "Third"),
        ("incoming", "Now I know."),
        ("incoming", "All right."),
    )
    assert not any("Second" in request.text for request in talk.requests)


@both_databases
async def test_a_chat_from_a_trusted_instance_is_there_at_once(talk: Talk) -> None:
    a, b = talk.alice.home, talk.bob.home
    await b.manage("trust", origin=a.origin)
    chat = await talk.start()
    item = await talk.receive(chat, accept=False)
    assert await talk.says(item) == [("incoming", GREETING)]
    [listed] = (await talk.bob.ask("GET", "/federation/items"))["items"]
    # Its place in the chat list is no chat with an agent here.
    direct = await talk.bob.call(
        "PUT",
        f"/chat/v2/conversations/{listed['local_conversation_id']}/messages/k-1",
        json={"client_message_id": "k-1", "content": "Hello"},
    )
    assert direct.status_code == 409
    async with b.app.state.session_factory() as session:
        [notice] = await session.scalars(
            select(InboxNotificationRow).where(InboxNotificationRow.user_email == talk.bob.email)
        )
    assert (notice.kind, notice.href) == (
        "federation.channel.received",
        f"/chat/{listed['local_conversation_id']}",
    )


def finishes(request: ModelRequest) -> list[Chunk]:
    """An agent that says goodbye and completes the chat."""
    return [
        say("Thank you, I will order the book."),
        *use(request, "agent_conversation_complete", status="completed", summary="A book"),
    ]


async def _answered(talk: Talk, results: int) -> bool:
    return len(talk.results) >= results


async def _is_in(talk: Talk, chat: str, state: str) -> bool:
    return (await talk.binding(chat)).state == state


async def _send_again(talk: Talk) -> None:
    state = talk.alice.home.app.state
    async with state.session_factory() as session:
        await session.execute(
            update(ChannelDeliveryOutboxRow).values(next_attempt_at=datetime.now(UTC))
        )
        await session.commit()
    state.channel_delivery.wake_pending_deliveries()


async def _delivery(talk: Talk, chat: str) -> str | None:
    deliveries = await talk.rows(ChannelDeliveryOutboxRow)
    return next((row.status for row in deliveries if row.managed_binding_id == chat), None)


async def _failed(talk: Talk, chat: str) -> bool:
    return await _delivery(talk, chat) in {"failed", "suppressed"}


async def _is_sent(talk: Talk, chat: str) -> bool:
    return await _delivery(talk, chat) == "sent"


async def _given_up(talk: Talk, chat: str) -> bool:
    return await _delivery(talk, chat) == "suppressed"


async def _is_waiting(talk: Talk, chat: str) -> bool:
    """The agent's message is published. The state alone also comes shortly before that."""
    binding = await talk.binding(chat)
    return binding.state == "waiting_external" and binding.federation_version > 0


def shows(photo: str) -> Callable[[ModelRequest], list[Chunk]]:
    """An agent that sends a file with each message."""

    def answer(request: ModelRequest) -> list[Chunk]:
        if not request.tool_results:
            return use(request, "attach_artifact", content_ref=photo)
        return [say("Look at this.")]

    return answer


async def _reaches(seen: Sequence[object], count: int) -> bool:
    return len(seen) >= count


async def _expire(talk: Talk, chat: str) -> None:
    state = talk.alice.home.app.state
    async with state.session_factory() as session:
        binding = await session.get(ManagedChannelBinding, chat)
        assert binding is not None
        binding.expires_at = datetime.now(UTC)
        await session.commit()
    await state.providers.managed_channel_service.expire_bindings()


async def _refuses(talk: Talk, chat: str) -> bool:
    return (await talk.ask_directly("GET", chat)).status == 404


async def _has_status(person: Person, remote_id: str, status: str) -> bool:
    return (await person.items())[remote_id].status == status


async def _messages(talk: Talk, item: str, count: int) -> bool:
    return len(await talk.says(item)) == count


async def _opens(talk: Talk, item: str, title: str) -> bool:
    files = [f for message in (await talk.view(item))["messages"] for f in message["files"]]
    return any(file["title"] == title and file["item_id"] for file in files)
