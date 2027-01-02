"""A program outside Cognis uses an agent here with an access key and the official client.

The program is a client of the ``a2a-sdk`` that talks to a complete application over TLS. What
it shares with people on other instances is tested in ``test_a2a_key_tasks``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from a2a.types import a2a_pb2
from sqlalchemy import update

import cognis.core.federation.service as federation_service
from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.key_gate import WRONG_PER_ADDRESS, WRONG_PER_KEY
from cognis.core.federation.local import (
    FederationUnavailableError,
    FederationUnavailableReason,
)
from cognis.store.federation_models import A2ATaskRow, AgentAccessKeyRow
from cognis.store.models import Conversation, DirectTurnRequestRow, Setting, SkillShareRow
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import (
    create_project,
    create_skill,
    create_user,
    disable_user,
    enable_user,
    update_agent,
)
from tests.unit.a2a_client_env import GARDENER_PROMPT, add_agent, api, raw_api, rows, settled
from tests.unit.a2a_env import OPEN, Gate, call, say
from tests.unit.external_agents_env import Program, Setup, outside, part

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
sqlite = pytest.mark.parametrize("backend", ["sqlite"])
KEYS = "/agents/gardener/access-keys"
LONG = "Ferns grow in the shade, and hostas. " * 12
DONE = a2a_pb2.TASK_STATE_COMPLETED


@pytest.fixture
async def setup(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Setup]:
    async with outside(backend, tmp_path, monkeypatch) as running:
        await add_agent(
            running.app,
            "gardener",
            GARDENER_PROMPT,
            display_name="Gardener",
            description="Knows plants.",
        )
        yield running


async def issue(setup: Setup, agent_id: str = "gardener", **choices: Any) -> tuple[str, str]:
    """Issue a key and look at it. Returns its ID and the secret."""
    path = f"/agents/{agent_id}/access-keys"
    issued = await api(setup.app, "POST", path, json={"name": "Planner", **choices})
    shown = await api(setup.app, "POST", f"{path}/{issued['access_key_id']}/secret")
    return issued["access_key_id"], shown["secret"]


async def program(setup: Setup, agent_id: str = "gardener", **choices: Any) -> Program:
    return Program(setup.app, agent_id, (await issue(setup, agent_id, **choices))[1])


async def set_policy(setup: Setup, **values: Any) -> None:
    async with setup.app.app.state.session_factory() as session:
        for key, value in values.items():
            await session.merge(
                Setting(key=f"federation.{key}", category="federation", value=value)
            )
        await session.commit()


async def set_keys_enabled(setup: Setup, enabled: bool) -> None:
    async with setup.app.app.state.session_factory() as session:
        await session.merge(
            Setting(key="a2a.access_keys_enabled", category="federation", value=enabled)
        )
        await session.commit()


def said(task: a2a_pb2.Task) -> str:
    return "".join(found.text for found in task.status.message.parts)


@both_databases
async def test_a_program_works_with_an_agent(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    issued = await api(
        setup.app, "POST", KEYS, json={"name": "Planner\u202e", "returns_documents": True}
    )
    key_id = issued["access_key_id"]
    assert (issued["name"], issued["status"], issued["step_profile_id"]) == (
        "Planner",
        "not_shown",
        "system:federation",
    )
    assert "secret" not in json.dumps(issued)
    # It opens nothing before its owner has seen it, and it is seen once.
    shown = await raw_api(setup.app, "POST", f"{KEYS}/{key_id}/secret")
    secret = shown.json()["secret"]
    assert shown.headers["cache-control"] == "no-store" and secret.startswith("cak_")
    again = await raw_api(setup.app, "POST", f"{KEYS}/{key_id}/secret")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_shown")
    [listed] = (await api(setup.app, "GET", KEYS))["keys"]
    assert (listed["status"], listed["last_used_at"]) == ("active", None)

    planner = Program(setup.app, "gardener", secret)
    assert shown.json()["card_url"] == f"{planner.url}/agent-card.json"
    card = (await planner.ask(path="/agent-card.json")).json()
    assert (card["name"], card["description"]) == ("Gardener", "Knows plants.")
    assert [
        scheme["httpAuthSecurityScheme"]["scheme"] for scheme in card["securitySchemes"].values()
    ] == ["Bearer"]
    assert "federation" not in json.dumps(card["securitySchemes"]).lower()

    # The answer is read while it is written, and the final one is whole.
    go_on = Gate()

    async def write(_: Any) -> Any:
        yield say(LONG)
        await go_on.wait()
        yield say("That is all.")

    setup.world.model.answer = write
    client = await planner.client()
    ask = a2a_pb2.Message(message_id="m-1", role=a2a_pb2.ROLE_USER, parts=[part("What grows?")])
    seen, task_id, context_id, last = "", "", "", a2a_pb2.TaskStatus()
    async for event in client.send_message(a2a_pb2.SendMessageRequest(message=ask)):
        if event.HasField("task"):
            task_id, context_id = event.task.id, event.task.context_id
        elif event.HasField("artifact_update"):
            text = event.artifact_update.artifact.parts[0].text
            seen = seen + text if event.artifact_update.append else text
            if seen:
                go_on.opened.set()
        else:
            last = event.status_update.status
    assert seen.startswith("Ferns grow")
    assert (last.state, last.message.parts[0].text) == (DONE, LONG + "That is all.")

    # Without a stream the answer to a message is the result, unless it is wanted at once.
    setup.world.model.answer = lambda request: (
        [say("See the plan.")]
        if request.tool_results
        else [call("write_deliverable", content="# Beds", title="Plan")]
    )
    notes = a2a_pb2.Part(raw=b"No roses", filename="notes.txt", media_type="text/plain")
    [answer] = await planner.say("Make a plan", notes, context_id=context_id)
    assert (answer.task.status.state, said(answer.task)) == (DONE, "See the plan.")
    assert answer.task.context_id == context_id and answer.task.id != task_id
    asked = setup.world.model.requests[-1]
    assert "No roses" in asked.text and "What grows?" in asked.text
    [file] = answer.task.artifacts
    assert (await planner.http.get(file.parts[0].url)).content == b"# Beds"

    slow = Gate()
    setup.world.model.answer = slow.answer(say("At last."))
    [at_once] = await planner.say("Think", wait=False)
    assert at_once.task.status.state != DONE
    slow.opened.set()

    async def over() -> bool:
        got = await client.get_task(a2a_pb2.GetTaskRequest(id=at_once.task.id))
        return got.status.state == DONE and said(got) == "At last."

    await settled(over)
    found = await client.list_tasks(a2a_pb2.ListTasksRequest())
    assert {task.id for task in found.tasks} == {task_id, answer.task.id, at_once.task.id}

    # The agent knows whom it talks to, and the program learns nothing about its owner.
    assert "External program context:" in asked.text and "Planner" in asked.text
    everything = json.dumps(card) + str(answer) + str(at_once) + str(found) + LONG
    assert "alice" not in everything.lower() and "PRIVATE PROMPT" not in everything
    # For the owner it is a conversation that they read and cannot write to.
    chats = await rows(setup.app, Conversation, agent_id="gardener")
    assert {chat.title for chat in chats} == {"Planner"}
    chat = f"/chat/v2/conversations/{chats[0].conversation_id}/messages/x"
    body = {"client_message_id": "x", "content": "Hi", "attachments": []}
    assert (await raw_api(setup.app, "PUT", chat, json=body)).status_code in {403, 409}
    [listed] = (await api(setup.app, "GET", KEYS))["keys"]
    assert listed["last_used_at"] is not None

    # The key itself is nowhere but in the answer that showed it.
    stored = [vars(row) for row in await rows(setup.app, AgentAccessKeyRow)]
    places = {
        "keys": repr(stored) + json.dumps(await api(setup.app, "GET", KEYS)),
        "events": json.dumps(setup.world.intaris.events, default=str),
        "model": "".join(request.text for request in setup.world.model.requests),
        **{
            f"log of {record.name}: {record.msg}": str(record.__dict__)
            for record in caplog.records
            # The program and its HTTP client run in this process as well.
            if not record.name.startswith(("httpcore", "httpx", "hpack", "a2a"))
        },
    }
    assert [name for name, text in places.items() if secret in text or secret[-43:] in text] == []


@both_databases
async def test_everything_that_is_wrong_with_a_key_looks_the_same(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.a2a.key_gate.WRONG_PER_ADDRESS", 1000)
    monkeypatch.setattr("cognis.core.a2a.key_gate.WRONG_PER_KEY", 1000)
    await add_agent(setup.app, "cook", "PROMPT")
    await add_agent(setup.app, "closed", "PROMPT")
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    key_id, secret = await issue(setup, expires_at=soon)
    revoked_id, revoked = await issue(setup)
    _, of_cook = await issue(setup, "cook")
    _, of_closed = await issue(setup, "closed")
    unseen = await api(setup.app, "POST", KEYS, json={"name": "Unseen"})
    good = Program(setup.app, "gardener", secret)
    sent = (await good.say("Hello"))[0].task.id
    await api(setup.app, "DELETE", f"{KEYS}/{revoked_id}")

    def guess(access_key_id: str) -> str:
        return f"cak_{access_key_id.removeprefix('fak_')}_{'A' * 43}"

    async def answers(agent_id: str, key: str | None) -> set[tuple[int, str, str]]:
        """What every route says, without what differs between two answers of any route."""
        them = Program(setup.app, agent_id, key)
        body = {"message": {"messageId": "x", "role": "ROLE_USER", "parts": [{"text": "x"}]}}
        found = [
            await them.ask(path="/agent-card.json"),
            await them.ask(),
            await them.ask(path=f"/tasks/{sent}"),
            await them.ask(path=f"/tasks/{sent}/files/dlv_{'0' * 32}"),
            await them.ask("POST", "/message:send", json=body),
            await them.ask("POST", "/message:stream", content=b"not JSON"),
            await them.ask("POST", f"/tasks/{sent}:cancel"),
            await them.ask("POST", f"/tasks/{sent}:subscribe"),
        ]
        vary = {"date", "x-request-id", "content-length"}
        return {
            (
                answer.status_code,
                answer.json()["error"]["code"] + answer.json()["error"]["message"],
                str(sorted((k, v) for k, v in answer.headers.items() if k not in vary)),
            )
            for answer in found
        }

    [nothing] = await answers("gardener", None)
    assert nothing[0] == 401
    wrong = {
        "unknown": ("gardener", guess("fak_" + "0" * 32)),
        "guessed": ("gardener", guess(key_id)),
        "cut": ("gardener", secret[:-1]),
        "no key": ("gardener", "cak_"),
        "not shown": ("gardener", guess(unseen["access_key_id"])),
        "revoked": ("gardener", revoked),
        "of another agent": ("gardener", of_cook),
        "no such agent": ("nobody", secret),
        "another agent": ("cook", secret),
    }
    for name, (agent_id, key) in wrong.items():
        assert await answers(agent_id, key) == {nothing}, name

    # The same for a right key, whatever ended what it allows.
    state = setup.app.app.state

    async def change(operation: Any) -> None:
        async with state.session_factory() as session:
            await operation(session)
            await session.commit()

    past = datetime.now(UTC) - timedelta(seconds=1)
    one = update(AgentAccessKeyRow).where(AgentAccessKeyRow.access_key_id == key_id)
    ends: dict[str, tuple[Any, Any]] = {
        "expired": (
            lambda s: s.execute(one.values(expires_at=past)),
            lambda s: s.execute(one.values(expires_at=None)),
        ),
        "owner disabled": (
            lambda s: disable_user(s, setup.app.email, None),
            lambda s: enable_user(s, setup.app.email),
        ),
        "agent suspended": (
            lambda s: update_agent(s, "gardener", updates={"status": "suspended"}),
            lambda s: update_agent(s, "gardener", updates={"status": "active"}),
        ),
    }
    for name, (end, undo) in ends.items():
        await change(end)
        assert await answers("gardener", secret) == {nothing}, name
        await change(undo)
        assert (await good.ask()).status_code == 200, name
    # Archiving an agent ends its keys for good.
    closed = Program(setup.app, "closed", of_closed)
    assert (await closed.ask()).status_code == 200
    await api(setup.app, "DELETE", "/agents/closed")
    assert await answers("closed", of_closed) == {nothing}
    assert [
        row.secret_hash for row in await rows(setup.app, AgentAccessKeyRow, agent_id="closed")
    ] == [None]

    # While access keys are off nobody can tell that there is anything.
    await set_keys_enabled(setup, False)
    assert {
        (await good.ask()).status_code,
        (await Program(setup.app, "x", secret).ask()).status_code,
    } == {404}


@sqlite
async def test_guessing_is_limited_per_key_and_per_address(setup: Setup) -> None:
    key_id, secret = await issue(setup)
    good = Program(setup.app, "gardener", secret)
    other = await program(setup)
    guess = Program(setup.app, "gardener", f"cak_{key_id.removeprefix('fak_')}_{'A' * 43}")
    codes = [(await guess.ask()).status_code for _ in range(WRONG_PER_KEY + 1)]
    assert codes == [401] * WRONG_PER_KEY + [429]
    # Nobody can go on guessing it, not even with the right one. Others at the address can work.
    assert (await good.ask()).status_code == 429
    assert (await other.ask()).status_code == 200
    unknown = [Program(setup.app, "gardener", f"cak_{n:032x}_{'A' * 43}") for n in range(60)]
    codes = [(await one.ask()).status_code for one in unknown[: WRONG_PER_ADDRESS - WRONG_PER_KEY]]
    assert set(codes) == {401}
    assert (await other.ask()).status_code == 429
    # It says nothing about federation between instances, whose requests have limits of their own.
    assert (await Program(setup.app, "gardener", None).ask()).status_code == 401


@both_databases
async def test_a_key_never_opens_a_project(setup: Setup) -> None:
    """The agent takes part in a project, and the program has nothing of that."""
    app = setup.app
    async with app.app.state.session_factory() as session:
        await create_user(session, "dora@example.com", "Dora", "!")
        project = await create_project(
            session,
            owner_email=app.email,
            name="Garden plans",
            description="PRIVATE plans",
            instructions="PRIVATE project rules",
        )
        await upsert_project_agent(
            session,
            project_id=project.project_id,
            agent_id="gardener",
            added_by=app.email,
            is_default=True,
            shared_with_members=True,
            shared_with_remote_members=True,
        )
        # Alice has it only through the project.
        skill = await create_skill(
            session,
            name="composting",
            instructions="PRIVATE know-how",
            owner_email="dora@example.com",
        )
        session.add(
            SkillShareRow(
                share_id="shr_1",
                skill_id=skill.skill_id,
                audience_type="project",
                audience_id=project.project_id,
                granted_by="dora@example.com",
            )
        )
        await session.commit()
    key_id, secret = await issue(setup)
    planner = Program(app, "gardener", secret)
    setup.world.model.answer = lambda request: (
        [say("Done.")] if request.tool_results else [call("skill_load", skill_id=skill.skill_id)]
    )
    [answer] = await planner.say("What are the plans?")
    assert said(answer.task) == "Done."
    [task] = await rows(app, A2ATaskRow)
    [chat] = await rows(app, Conversation, agent_id="gardener")
    assert (task.project_id, chat.project_id, chat.visibility) == (None, None, "private")
    seen = "".join(request.text for request in setup.world.model.requests)
    assert "PRIVATE PROMPT" in GARDENER_PROMPT and "Garden plans" not in seen
    assert "PRIVATE" not in seen.replace(GARDENER_PROMPT, "")

    # The names that members on other instances use for an agent of a project open nothing.
    for name in (f"{project.project_id}-gardener", f"fgr_{'0' * 32}-gardener"):
        assert (await Program(app, name, secret).ask(path="/agent-card.json")).status_code == 401
    # Nor does work for a project, however it got into the table.
    agents = app.app.state.tool_router.remote_agents
    caller = KeyCaller(key_id)
    async with app.app.state.session_factory() as session:
        again = agents.authorize_again
        assert await again(session, caller, "gardener", project.project_id) is None
        assert (await again(session, caller, "gardener", None)).project_id is None


@both_databases
async def test_a_program_is_alone_with_its_agent(setup: Setup) -> None:
    await add_agent(setup.app, "cook", "PROMPT")
    one, two, cook = await program(setup), await program(setup), await program(setup, "cook")
    [first] = await one.say("My secret is walnut")
    task_id, context_id = first.task.id, first.task.context_id
    for other in (two, cook):
        assert (await other.ask()).json()["tasks"] == []
        for method, path in (
            ("GET", f"/tasks/{task_id}"),
            ("POST", f"/tasks/{task_id}:cancel"),
            ("POST", f"/tasks/{task_id}:subscribe"),
        ):
            assert (await other.ask(method, path)).status_code == 404
        message = {
            "messageId": "x",
            "role": "ROLE_USER",
            "contextId": context_id,
            "parts": [{"text": "x"}],
        }
        refused = await other.ask("POST", "/message:send", json={"message": message})
        assert refused.status_code == 404
    # The same ID of a message is another message for each of them.
    ids = {(await who.say("Hi", message_id="same"))[0].task.id for who in (one, two, cook)}
    assert len(ids) == 3
    tasks = await rows(setup.app, A2ATaskRow)
    assert all(task.principal_id is None and task.access_key_id for task in tasks)
    assert len({task.conversation_id for task in tasks}) == 4

    # The key is nothing anywhere else: not to the API, and not to what instances share.
    secret = one.http.headers["authorization"]
    for path in (
        "/api/v1/agents",
        "/api/v1/conversations",
        "/api/v1/agents/gardener/access-keys",
        "/api/v1/federation/people?query=alice",
    ):
        answer = await one.http.get(f"{setup.app.origin}{path}", headers={"authorization": secret})
        assert answer.status_code == 401, path
    for path in (
        "/fed/v1/resources/grant/x",
        "/fed/v1/documents/x",
        "/fed/v1/channels/x",
        "/fed/v1/directory",
    ):
        assert (await one.http.get(f"{setup.app.origin}{path}")).status_code in {401, 404}, path


@sqlite
@pytest.mark.parametrize("way", ["revoke", "keys_off", "block", "disabled", "expired"])
async def test_the_end_of_the_access_ends_what_runs(setup: Setup, way: str) -> None:
    origin = "https://planner.example.net"
    key_id, secret = await issue(setup, origin=origin)
    planner = Program(setup.app, "gardener", secret)
    gate = Gate()
    setup.world.model.answer = gate.answer(say("Too late."))
    stream = (await planner.client()).send_message(
        a2a_pb2.SendMessageRequest(
            message=a2a_pb2.Message(message_id="m", role=a2a_pb2.ROLE_USER, parts=[part("Go")])
        )
    )
    await anext(stream)
    await gate.until_reached()

    async def rest() -> list[Any]:
        return [event async for event in stream]

    listening = asyncio.create_task(rest())
    started = asyncio.get_running_loop().time()
    async with setup.app.app.state.session_factory() as session:
        if way == "disabled":
            await disable_user(session, setup.app.email, None)
        elif way == "expired":
            await session.execute(
                update(AgentAccessKeyRow).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
        await session.commit()
    if way == "revoke":
        await api(setup.app, "DELETE", f"{KEYS}/{key_id}")
    elif way == "block":
        await set_policy(setup, blocked_instances=[origin])
    elif way == "keys_off":
        await set_keys_enabled(setup, False)

    async with asyncio.timeout(20):
        events = await listening
        while (await rows(setup.app, A2ATaskRow))[0].state in OPEN:
            await asyncio.sleep(0.05)
    took = asyncio.get_running_loop().time() - started
    # At once after a revoke, which nobody has to find by looking.
    assert took < (5 if way == "revoke" else 16)
    assert DONE not in [event.status_update.status.state for event in events]
    [task] = await rows(setup.app, A2ATaskRow)
    [turn] = await rows(setup.app, DirectTurnRequestRow)
    assert (task.state, task.error_code, turn.status) == ("rejected", "access_ended", "cancelled")
    gate.opened.set()
    assert "Too late." not in json.dumps(setup.world.intaris.events, default=str)


@both_databases
async def test_keys_do_not_depend_on_federation(setup: Setup) -> None:
    """Only the administrator's switch for keys and the blocked instances hold for programs."""
    named = await program(setup, origin="https://planner.example.net")
    nowhere = await program(setup)

    async def works() -> tuple[bool, bool]:
        return (await named.ask()).status_code == 200, (await nowhere.ask()).status_code == 200

    async def shown() -> tuple[list[tuple[str, str | None]], str | None]:
        page = await api(setup.app, "GET", KEYS)
        keys = sorted(page["keys"], key=lambda key: key["origin"] or "~")
        return [(key["status"], key["unavailable_reason"]) for key in keys], page[
            "unavailable_reason"
        ]

    assert await works() == (True, True)
    # Federation that trusts nobody, or no federation at all, changes nothing for keys.
    await set_policy(setup, mode="allowlist", trusted_instances=[])
    assert await works() == (True, True)
    assert await shown() == ([("active", None), ("active", None)], None)
    await set_policy(setup, mode="off")
    assert await works() == (True, True)
    # Also new keys can be issued and shown.
    assert (await program(setup)).http is not None
    # A blocked origin stays refused, and the owner learns why.
    await set_policy(setup, blocked_instances=["https://planner.example.net"])
    assert await works() == (False, True)
    assert (await shown())[0][:2] == [("unavailable", "origin_blocked"), ("active", None)]
    # The administrator's switch ends every key.
    await set_policy(setup, blocked_instances=[])
    await set_keys_enabled(setup, False)
    assert await works() == (False, False)
    statuses, reason = await shown()
    assert reason == "access_keys_disabled"
    assert set(statuses) == {("unavailable", "access_keys_disabled")}
    refused = await raw_api(setup.app, "POST", KEYS, json={"name": "Late"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (
        409,
        "access_keys_disabled",
    )
    await set_keys_enabled(setup, True)
    assert await works() == (True, True)


def without_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the instance that starts next one that has never had a federation key."""

    def missing(_: Any) -> Any:
        raise FederationUnavailableError(FederationUnavailableReason.KEY_MISSING)

    monkeypatch.setattr(federation_service, "load_local_instance", missing)


@pytest.fixture
def no_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """An instance that has never had a federation key."""
    without_signing_key(monkeypatch)


@both_databases
async def test_a_key_works_without_a_federation_key(no_signing_key: None, setup: Setup) -> None:
    assert setup.app.app.state.federation.runtime is None
    issued = await api(setup.app, "POST", KEYS, json={"name": "Planner"})
    shown = await api(setup.app, "POST", f"{KEYS}/{issued['access_key_id']}/secret")
    planner = Program(setup.app, "gardener", shown["secret"])
    assert shown["card_url"] == f"{planner.url}/agent-card.json"
    card = (await planner.ask(path="/agent-card.json")).json()
    assert card["name"] == "Gardener"
    setup.world.model.answer = lambda request: [say("Ferns.")]
    [answer] = await planner.say("What grows?")
    assert (answer.task.status.state, said(answer.task)) == (DONE, "Ferns.")
    [listed] = (await api(setup.app, "GET", KEYS))["keys"]
    assert (listed["status"], listed["unavailable_reason"]) == ("active", None)


@sqlite
async def test_what_an_owner_can_issue(setup: Setup) -> None:
    async def refused(path: str = KEYS, **fields: Any) -> tuple[int, str]:
        answer = await raw_api(setup.app, "POST", path, json={"name": "Planner", **fields})
        return answer.status_code, answer.json()["error"]["code"]

    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    for wrong in (
        {"name": " \u200b "},
        {"expires_at": past},
        {"expires_at": "2099-01-01T00:00:00"},
        {"step_profile_id": "system:default"},
        {"step_profile_id": "system:document-chat"},
        {"step_profile_id": "nothing"},
        {"origin": "http://planner.example.net"},
        {"origin": "https://planner.example.net/path"},
        {"origin": "https://10.0.0.1"},
        {"origin": setup.app.origin},
    ):
        assert await refused(**wrong) == (400, "validation_error"), wrong
    assert await refused("/agents/nobody/access-keys") == (404, "not_found")
    assert await rows(setup.app, AgentAccessKeyRow) == []

    # A system profile made for another surface bounds neither a key nor the agent, and the
    # refusal says what to choose.
    for path in (KEYS, "/agents/gardener/federation"):
        answer = await raw_api(
            setup.app,
            "PATCH" if path.endswith("federation") else "POST",
            path,
            json={"name": "Planner", "step_profile_id": "system:document-chat"},
        )
        assert (answer.status_code, answer.json()["error"]["code"]) == (400, "validation_error")
        assert "Choose system:federation or a hard profile that a user" in str(answer.json())
    federation = await api(setup.app, "GET", "/agents/gardener/federation")
    assert federation["step_profile_id"] == "system:federation"

    # Without a choice a key gets what the agent gives to people on other instances.
    await api(setup.app, "PATCH", "/agents/gardener/federation", json={"returns_documents": True})
    first = await api(setup.app, "POST", KEYS, json={"name": "A"})
    second = await api(setup.app, "POST", KEYS, json={"name": "B", "returns_documents": False})
    assert (first["returns_documents"], second["returns_documents"]) == (True, False)

    state = setup.app.app.state
    # Somebody else's agent is no agent, and an API key of alice's cannot look at a secret.
    api_key = await api(setup.app, "POST", "/auth/api-keys", json={"name": "script"})
    token = next(value for value in api_key.values() if isinstance(value, str) and len(value) > 30)
    path = f"{KEYS}/{first['access_key_id']}/secret"
    script = Program(setup.app, "gardener", None).http
    answer = await script.post(f"{setup.app.origin}/api/v1{path}", headers={"X-API-Key": token})
    assert answer.status_code in {401, 403}
    await set_keys_enabled(setup, False)
    assert await refused() == (409, "access_keys_disabled")
    answer = await raw_api(setup.app, "POST", path)
    assert answer.json()["error"]["code"] == "access_keys_disabled"
    # What exists can still be seen and revoked.
    assert len((await api(setup.app, "GET", KEYS))["keys"]) == 2
    await api(setup.app, "DELETE", f"{KEYS}/{first['access_key_id']}")
    assert state.access_keys is not None
    assert len((await api(setup.app, "GET", KEYS))["keys"]) == 1
