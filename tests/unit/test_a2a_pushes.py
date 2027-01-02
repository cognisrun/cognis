"""A program with an access key hears that its task changed (spec 11.6).

Its server is a real one on an address of its own, and so is a second one that must never be
asked. The client of the ``a2a-sdk`` sets the address.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from a2a.types import a2a_pb2
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from cognis.core.a2a import pushes
from cognis.core.federation.instances import utc_now
from cognis.core.user_deletion import delete_user_data
from cognis.store.federation_models import (
    A2APushRow,
    A2ARemoteTaskRow,
    A2ATaskRow,
    AgentAccessKeyRow,
    ExternalAgentRow,
)
from cognis.store.queries import create_user, disable_user
from tests.unit.a2a_client_env import (
    GARDENER_PROMPT,
    Chat,
    add_agent,
    api,
    raw_api,
    rows,
    settled,
)
from tests.unit.a2a_env import Gate, say
from tests.unit.external_agents_env import (
    AGENT_HOST,
    TOKEN_HOST,
    ExternalAgent,
    Program,
    Setup,
    TokenServer,
    outside,
    part,
)
from tests.unit.test_a2a_access_keys import (
    issue,
    set_keys_enabled,
    set_policy,
    without_signing_key,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
sqlite = pytest.mark.parametrize("backend", ["sqlite"])
HOOK = "/hooks/cognis?for=alice"


@dataclass
class Listener:
    """The server of the program. It counts what arrives."""

    server: ExternalAgent
    # Answers instead of 204, the next one first.
    answers: list[Response] = field(default_factory=list)
    got: list[tuple[str, dict[str, str], Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.server.before = self._take

    async def _take(self, request: Request) -> Response:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        self.got.append((path, dict(request.headers), json.loads(await request.body())))
        return self.answers.pop(0) if self.answers else Response(status_code=204)

    @property
    def states(self) -> list[str]:
        """The states that arrived, without repetitions."""
        found = [body["statusUpdate"]["status"]["state"] for _, _, body in self.got]
        return [state for at, state in enumerate(found) if found[at - 1 : at] != [state]]


@pytest.fixture
async def setup(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Setup]:
    monkeypatch.setattr(pushes, "_FIRST_WAIT", timedelta(seconds=0.2))
    monkeypatch.setattr(pushes, "_LONGEST_WAIT", timedelta(seconds=0.4))
    monkeypatch.setattr(pushes, "_INTERVAL", 0.2)
    async with outside(backend, tmp_path, monkeypatch) as running:
        await add_agent(running.app, "gardener", GARDENER_PROMPT, display_name="Gardener")
        yield running


async def ask_for_pushes(
    program: Program, url: str, *, text: str = "What grows?", **config: Any
) -> a2a_pb2.Task:
    """Send a message that brings the address, and return the task at once."""
    message = a2a_pb2.Message(message_id=text, role=a2a_pb2.ROLE_USER, parts=[part(text)])
    request = a2a_pb2.SendMessageRequest(message=message)
    request.configuration.return_immediately = True
    request.configuration.task_push_notification_config.CopyFrom(
        a2a_pb2.TaskPushNotificationConfig(url=url, **config)
    )
    client = await program.client(streaming=False)
    [event] = [event async for event in client.send_message(request)]
    return event.task


def error(answer: Any) -> tuple[int, str]:
    found = answer.json()["error"]
    return answer.status_code, found["details"][0]["reason"]


@both_databases
async def test_a_program_hears_how_its_task_is_and_nothing_of_the_content(setup: Setup) -> None:
    listener = Listener(setup.agent)
    key_id, secret = await issue(setup, origin=setup.agent.origin)
    program = Program(setup.app, "gardener", secret)
    card = (await program.ask(path="/agent-card.json")).json()
    assert card["capabilities"]["pushNotifications"] is True
    gate = Gate()
    setup.world.model.answer = gate.answer(say("PRIVATE Ferns."))
    login = a2a_pb2.AuthenticationInfo(scheme="Bearer", credentials="synthetic-hook-secret")
    task = await ask_for_pushes(
        program, f"{setup.agent.origin}{HOOK}", token="synthetic-token", authentication=login
    )

    async def heard_of_the_work() -> bool:
        return listener.states[-1:] == ["TASK_STATE_WORKING"]

    await settled(heard_of_the_work)
    # What the program gave for itself is stored encrypted, and not told again.
    [row] = await rows(setup.app, A2APushRow)
    assert b"synthetic" not in row.sealed and row.target == HOOK
    [config] = (await program.ask(path=f"/tasks/{task.id}/pushNotificationConfigs")).json()[
        "configs"
    ]
    assert config == {
        "id": row.config_id,
        "taskId": task.id,
        "url": f"{setup.agent.origin}{HOOK}",
    }

    gate.opened.set()

    async def told() -> bool:
        return not await rows(setup.app, A2APushRow)

    await settled(told)
    assert listener.states[-1] == "TASK_STATE_COMPLETED"
    for path, headers, body in listener.got:
        assert path == HOOK
        assert headers["x-a2a-notification-token"] == "synthetic-token"
        assert headers["authorization"] == "Bearer synthetic-hook-secret"
        assert body == {
            "statusUpdate": {
                "taskId": task.id,
                "contextId": task.context_id,
                "status": {"state": body["statusUpdate"]["status"]["state"]},
            }
        }
    everything = json.dumps(listener.got)
    assert not any(word in everything for word in ("PRIVATE", "alice@", "Gardener", key_id, secret))


@both_databases
async def test_addresses_are_set_listed_and_forgotten(setup: Setup) -> None:
    Listener(setup.agent)
    program = Program(setup.app, "gardener", (await issue(setup, origin=setup.agent.origin))[1])
    other = Program(setup.app, "gardener", (await issue(setup, origin=setup.agent.origin))[1])
    gate = Gate()
    setup.world.model.answer = gate.answer(say("Ferns."))
    [sent] = await program.say("Think", wait=False)
    client = await program.client()
    url = f"{setup.agent.origin}/hook"

    def config(name: str) -> a2a_pb2.TaskPushNotificationConfig:
        return a2a_pb2.TaskPushNotificationConfig(id=name, task_id=sent.task.id, url=url)

    for number in range(pushes.MAX_PER_TASK):
        made = await client.create_task_push_notification_config(config(f"c-{number}"))
        assert (made.id, made.url, made.task_id) == (f"c-{number}", url, sent.task.id)
    # The same ID replaces, and another one is one too many.
    await client.create_task_push_notification_config(config("c-0"))
    path = f"/tasks/{sent.task.id}/pushNotificationConfigs"
    refused = await program.ask("POST", path, json={"id": "c-9", "url": url})
    assert refused.status_code == 400
    # Another program knows neither the task nor its addresses.
    for method, where in (("GET", path), ("GET", f"{path}/c-0"), ("DELETE", f"{path}/c-0")):
        assert (await other.ask(method, where)).status_code == 404
    assert (await other.ask("POST", path, json={"url": url})).status_code == 404
    # Without a key there is no such path, also for an instance.
    assert (await Program(setup.app, "gardener", None).ask(path=path)).status_code == 404

    wanted = a2a_pb2.GetTaskPushNotificationConfigRequest(task_id=sent.task.id, id="c-1")
    assert (await client.get_task_push_notification_config(wanted)).id == "c-1"
    await client.delete_task_push_notification_config(
        a2a_pb2.DeleteTaskPushNotificationConfigRequest(task_id=sent.task.id, id="c-1")
    )
    assert (await program.ask(path=f"{path}/c-1")).status_code == 404
    listed = (await program.ask(path=path)).json()["configs"]
    assert {one["id"] for one in listed} == {"c-0", "c-2", "c-3", "c-4"}
    gate.opened.set()


@sqlite
async def test_a_push_goes_to_the_registered_origin_and_nowhere_else(setup: Setup) -> None:
    listener = Listener(setup.agent)
    here = setup.agent.origin
    program = Program(setup.app, "gardener", (await issue(setup, origin=here))[1])
    async with TokenServer(setup.authority).running() as elsewhere:
        [sent] = await program.say("Think")
        path = f"/tasks/{sent.task.id}/pushNotificationConfigs"
        body = {"messageId": "x", "role": "ROLE_USER", "parts": [{"text": "x"}]}
        for url in (
            f"{elsewhere.origin}/hook",
            "https://10.0.0.1/hook",
            "https://localhost/hook",
            f"http://{setup.agent.host}/hook",
            f"https://{AGENT_HOST}/hook",
            f"{here}.evil.example.net/hook",
            f"https://user@{setup.agent.host}/hook",
            f"{here}/../hook",
            "",
        ):
            answer = await program.ask("POST", path, json={"url": url})
            assert error(answer) == (400, "INVALID_PARAMS"), url
            # A message with such an address is not accepted either, so no work starts.
            options = {"taskPushNotificationConfig": {"url": url}}
            answer = await program.ask(
                "POST", "/message:send", json={"message": body, "configuration": options}
            )
            assert answer.status_code == 400
        for wrong in (
            {"token": "a\r\nX-Injected: 1"},
            {"authentication": {"scheme": "Bearer", "credentials": "a\nb"}},
            {"authentication": {"scheme": "Bearer: x\r\n", "credentials": "a"}},
            {"id": "../x"},
        ):
            answer = await program.ask("POST", path, json={"url": f"{here}/hook", **wrong})
            assert answer.status_code == 400, wrong
        assert await rows(setup.app, A2APushRow) == []

        # An answer that leads elsewhere is a failure, and what the program gave stays here.
        listener.answers = [RedirectResponse(f"{elsewhere.origin}/stolen", 307)] * 3
        await ask_for_pushes(program, f"{here}/hook", text="Again", token="synthetic-token")

        async def told() -> bool:
            return not await rows(setup.app, A2APushRow)

        await settled(told)
        assert listener.states[-1] == "TASK_STATE_COMPLETED"
        assert len(listener.got) > 3 and elsewhere.asked == []

    # A key without an origin has no push notifications, and its card says so.
    without = Program(setup.app, "gardener", (await issue(setup))[1])
    card = (await without.ask(path="/agent-card.json")).json()
    assert not card["capabilities"].get("pushNotifications")
    [sent] = await without.say("Think")
    answer = await without.ask(
        "POST", f"/tasks/{sent.task.id}/pushNotificationConfigs", json={"url": f"{here}/hook"}
    )
    assert error(answer) == (400, "PUSH_NOTIFICATION_NOT_SUPPORTED")


@pytest.fixture
def no_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """An instance that has never had a federation key."""
    without_signing_key(monkeypatch)


@both_databases
async def test_pushes_work_without_a_federation_key(no_signing_key: None, setup: Setup) -> None:
    assert setup.app.app.state.federation.runtime is None
    listener = Listener(setup.agent)
    here = setup.agent.origin
    program = Program(setup.app, "gardener", (await issue(setup, origin=here))[1])
    async with TokenServer(setup.authority).running() as elsewhere:
        # The transport without a key keeps the rules: an answer that leads elsewhere fails.
        listener.answers = [RedirectResponse(f"{elsewhere.origin}/stolen", 307)]
        task = await ask_for_pushes(program, f"{here}{HOOK}", token="synthetic-token")

        async def told() -> bool:
            return not await rows(setup.app, A2APushRow)

        await settled(told)
        assert listener.states[-1] == "TASK_STATE_COMPLETED"
        assert elsewhere.asked == []
    for path, headers, body in listener.got:
        assert (path, headers["x-a2a-notification-token"]) == (HOOK, "synthetic-token")
        assert body["statusUpdate"]["taskId"] == task.id
        assert not {"authorization", "signature", "signature-input"} & set(headers)


@sqlite
async def test_an_address_that_leads_into_this_network_later(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    listener = Listener(setup.agent)
    monkeypatch.setattr(pushes, "_ENOUGH_ATTEMPTS", 3)
    program = Program(setup.app, "gardener", (await issue(setup, origin=setup.agent.origin))[1])
    connected: list[str] = []
    connect, resolve = socket.socket.connect, socket.getaddrinfo

    def look_up(host: Any, port: Any, *arguments: Any, **options: Any) -> Any:
        if host != AGENT_HOST:
            return resolve(host, port, *arguments, **options)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", port))]

    def watch(self: socket.socket, address: Any) -> Any:
        connected.append(address[0])
        return connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setattr(socket.socket, "connect", watch)
    await ask_for_pushes(program, f"{setup.agent.origin}/hook")

    async def gave_up() -> bool:
        return not await rows(setup.app, A2APushRow)

    # Nobody takes it, so after some attempts the address is forgotten.
    await settled(gave_up)
    assert listener.got == [] and "10.0.0.5" not in connected


@sqlite
@pytest.mark.parametrize("way", ["revoke", "keys_off", "block", "disabled"])
async def test_the_end_of_the_access_ends_the_pushes(setup: Setup, way: str) -> None:
    listener = Listener(setup.agent)
    key_id, secret = await issue(setup, origin=setup.agent.origin)
    program = Program(setup.app, "gardener", secret)
    gate = Gate()
    setup.world.model.answer = gate.answer(say("Ferns."))
    await ask_for_pushes(program, f"{setup.agent.origin}/hook")

    async def heard() -> bool:
        return bool(listener.got)

    await settled(heard)
    await gate.until_reached()
    if way == "revoke":
        await api(setup.app, "DELETE", f"/agents/gardener/access-keys/{key_id}")
    elif way == "disabled":
        async with setup.app.app.state.session_factory() as session:
            await disable_user(session, setup.app.email, None)
            await session.commit()
    elif way == "keys_off":
        await set_keys_enabled(setup, False)
    else:
        await set_policy(setup, blocked_instances=[setup.agent.origin])
    gate.opened.set()
    before = len(listener.got)

    async def forgotten() -> bool:
        return not await rows(setup.app, A2APushRow)

    async with asyncio.timeout(16):
        await settled(forgotten)
    # Not even that the work was stopped.
    assert not {"TASK_STATE_REJECTED", "TASK_STATE_CANCELED"} & set(listener.states)
    assert len(listener.got) <= before + 1


@both_databases
async def test_an_address_that_replaces_another_one_hears_the_state_as_well(setup: Setup) -> None:
    here = setup.agent.origin
    program = Program(setup.app, "gardener", (await issue(setup, origin=here))[1])
    asked: dict[str, list[str]] = {"/old": [], "/new": []}
    reached, answer = asyncio.Event(), asyncio.Event()

    async def listen(request: Request) -> Response:
        body = await request.json()
        asked[request.url.path].append(body["statusUpdate"]["status"]["state"])
        if request.url.path == "/old" and asked["/old"][-1] == "TASK_STATE_COMPLETED":
            reached.set()
            await answer.wait()
        return Response(status_code=204)

    setup.agent.before = listen
    task = await ask_for_pushes(program, f"{here}/old", id="mine")
    async with asyncio.timeout(60):
        await reached.wait()
    path = f"/tasks/{task.id}/pushNotificationConfigs"
    await raw_ok(program, path, {"id": "mine", "url": f"{here}/new"})
    # The old address took the final state only now.
    answer.set()

    async def told() -> bool:
        return asked["/new"] == ["TASK_STATE_COMPLETED"] and not await rows(setup.app, A2APushRow)

    await settled(told)


@both_databases
async def test_everything_goes_with_the_account(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keys, the work and the addresses of programs, and what the person added outside."""
    app, factory = setup.app, setup.app.app.state.session_factory
    listener = Listener(setup.agent)
    here = setup.agent.origin
    _, secret = await issue(setup, origin=here)
    mine = Program(app, "gardener", secret)
    # Nobody takes the push, so its address is still there.
    monkeypatch.setattr(pushes, "_ENOUGH_ATTEMPTS", 1_000_000)
    listener.answers = [Response(status_code=503) for _ in range(1000)]
    task = await ask_for_pushes(mine, f"{here}/hook")
    # The same server is the agent that alice adds. It does not know the path of the push.
    setup.agent.before = None
    outside_agent = await setup.add()
    chat = await Chat.start(app, outside_agent["agent_id"])
    await chat.send("Hello")
    assert (await chat.idle()).status == "completed"
    # Somebody else's key stays, and works.
    async with factory() as session:
        for email in ("bob@example.com", "root@example.com"):
            await create_user(session, email, email, "!", role="admin")
        await session.commit()
    await add_agent(app, "cook", "PROMPT", owner="bob@example.com")
    keys = app.app.state.access_keys
    theirs = await keys.issue("bob@example.com", "cook", name="Planner")
    other = Program(app, "cook", await keys.show("bob@example.com", "cook", theirs.access_key_id))
    tables = (AgentAccessKeyRow, A2ATaskRow, A2APushRow, ExternalAgentRow, A2ARemoteTaskRow)
    assert [len(await rows(app, table)) for table in tables] == [2, 1, 1, 1, 1]

    async with factory() as session:
        await disable_user(session, app.email, "root@example.com")
        deleted = await delete_user_data(
            session,
            app.email,
            actor_email="root@example.com",
            artifact_store=app.app.state.artifact_store,
        )
        await session.commit()
    assert {table.__tablename__: deleted.get(table.__tablename__) for table in tables} == {
        table.__tablename__: 1 for table in tables
    }
    assert [len(await rows(app, table)) for table in tables] == [1, 0, 0, 0, 0]
    for path in ("/agent-card.json", "/tasks", f"/tasks/{task.id}"):
        assert (await mine.ask(path=path)).status_code == 401
    assert (await other.ask(path="/agent-card.json")).status_code == 200


@sqlite
async def test_a_slow_program_does_not_hold_up_another(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nobody gives up on the slow one meanwhile.
    monkeypatch.setattr(pushes, "_SECONDS", 600.0)
    slow, quick = Listener(setup.agent), []
    waiting = asyncio.Event()

    async def hold(request: Request) -> Response:
        if request.url.path == "/quick":
            quick.append(await request.json())
        else:
            await waiting.wait()
        return Response(status_code=200, content=b"thanks")

    slow.server.before = hold
    origin = setup.agent.origin
    one = Program(setup.app, "gardener", (await issue(setup, origin=origin))[1])
    two = Program(setup.app, "gardener", (await issue(setup, origin=origin))[1])
    for number in range(2):
        task = await ask_for_pushes(one, f"{origin}/slow", text=f"slow {number}", id="a")
        path = f"/tasks/{task.id}/pushNotificationConfigs"
        for name in ("b", "c", "d"):
            await raw_ok(one, path, {"id": name, "url": f"{origin}/slow"})

    async def is_free() -> bool:
        # The agent works for two at once, and refuses a third.
        return all(task.state == "completed" for task in await rows(setup.app, A2ATaskRow))

    await settled(is_free)
    await ask_for_pushes(two, f"{origin}/quick", text="quick")

    async def arrived() -> bool:
        return any("COMPLETED" in str(body) for body in quick)

    await settled(arrived)
    waiting.set()
    assert (await raw_api(setup.app, "GET", "/agents/gardener")).status_code == 200


@both_databases
@pytest.mark.parametrize(("programs", "tasks"), [(1, 300), (40, 20)])
async def test_no_number_of_addresses_of_others_holds_up_a_program(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, programs: int, tasks: int
) -> None:
    """Their servers take each push and never answer. One of them alone has more addresses than
    one look for due pushes used to take, or they are more programs than pushes at once."""
    monkeypatch.setattr(pushes, "_SECONDS", 600.0 if programs == 1 else 1.0)
    waiting = asyncio.Event()

    async def hold(_: Request) -> Response:
        await waiting.wait()
        return Response(status_code=204)

    setup.agent.before = hold
    first, _ = await issue(setup, origin=setup.agent.origin)
    quick = ExternalAgent(setup.authority, host=TOKEN_HOST)
    heard = Listener(quick)
    mine = Program(setup.app, "gardener", (await issue(setup, origin=quick.origin))[1])
    now, sealer = utc_now(), setup.app.app.state.a2a_pushes._sealer
    async with setup.app.app.state.session_factory() as session:
        key = await session.get(AgentAccessKeyRow, first)
        columns = {column.name: getattr(key, column.name) for column in key.__table__.columns}
        slow = [first, *(f"slow-{number}" for number in range(1, programs))]
        session.add_all(
            AgentAccessKeyRow(**{**columns, "access_key_id": key_id, "secret_hash": key_id})
            for key_id in slow[1:]
        )
        await session.flush()
        places = [(key_id, f"{key_id} {number}") for key_id in slow for number in range(tasks)]
        session.add_all(
            A2ATaskRow(
                task_id=task_id,
                context_id="c-1",
                access_key_id=key_id,
                agent_id="gardener",
                message_id=task_id,
                message_hash="h",
                state="rejected",
                artifact_ids=[],
                created_at=now,
                updated_at=now,
            )
            for key_id, task_id in places
        )
        await session.flush()
        session.add_all(
            A2APushRow(
                task_id=task_id,
                config_id=name,
                access_key_id=key_id,
                target="/slow",
                sealed=sealer.seal(["", "", ""], f"{task_id} {name}"),
                sent_version=0,
                attempts=0,
                next_at=now - timedelta(minutes=1),
                created_at=now,
            )
            for key_id, task_id in places
            for name in "abcde"
        )
        await session.commit()
    async with quick.running():
        await ask_for_pushes(mine, f"{quick.origin}/hook")
        try:
            async with asyncio.timeout(20):
                while not heard.got:
                    await asyncio.sleep(0.1)
        finally:
            waiting.set()


async def raw_ok(program: Program, path: str, body: Any) -> None:
    assert (await program.ask("POST", path, json=body)).status_code == 200
