"""A person on one instance uses an agent on another, over real TLS connections."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from a2a.types import a2a_pb2
from google.protobuf import json_format

from cognis.core.a2a.remote_tasks import RemoteTasks
from cognis.core.federation.identity import parse_handle
from cognis.core.federation.intake import RemoteChange
from cognis.store.queries import create_agent, create_executor
from tests.unit.a2a_env import OWNER, Gate, World, call, say
from tests.unit.executor_rules_env import DONE, Crew, run_command, script
from tests.unit.test_federation_two_instances import (  # noqa: F401
    Application,
    arrived,
    authority,
    clock,
    eventually,
    pair,
)


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    """Replaces the model, Intaris and Mnemory before the applications of ``pair`` start."""
    world = World()
    world.install(monkeypatch)
    return world


@pytest.fixture(autouse=True)
def changes(monkeypatch: pytest.MonkeyPatch) -> list[RemoteChange]:
    """What the instances heard about tasks elsewhere. Nobody here waits for one of them."""
    changes: list[RemoteChange] = []

    async def remember(_: RemoteTasks, change: RemoteChange) -> None:
        changes.append(change)

    monkeypatch.setattr(RemoteTasks, "apply", remember)
    return changes


class Person:
    """Somebody on one instance who talks A2A to an agent on another one."""

    def __init__(self, home: Application, there: Application, agent: str) -> None:
        self.home = home
        self.there = there
        self.path = f"/a2a/v1/agents/{agent}"
        self.handle = home.handle

    async def ask(self, method: str, path: str, **options: Any) -> Any:
        options.setdefault("headers", {"A2A-Version": "1.0"})
        return await self.home.federation.runtime.client.request(
            self.there.origin,
            method,
            f"{self.path}{path}",
            subject=parse_handle(self.handle),
            max_response_bytes=1_000_000,
            **options,
        )

    async def send(self, message_id: str, text: str, **ids: str) -> Any:
        body = {"messageId": message_id, "role": "ROLE_USER", "parts": [{"text": text}], **ids}
        return await self.ask("POST", "/message:send", body=json.dumps({"message": body}).encode())

    async def task(self, task_id: str) -> a2a_pb2.Task:
        answer = await self.ask("GET", f"/tasks/{task_id}")
        assert answer.status == 200, answer.body
        return json_format.Parse(answer.body, a2a_pb2.Task())


def sent_task(answer: Any) -> a2a_pb2.Task:
    assert answer.status == 200, answer.body
    return json_format.Parse(answer.body, a2a_pb2.SendMessageResponse()).task


async def own_api(app: Application, method: str, path: str, **options: Any) -> Any:
    """Use an instance's own API as its person."""
    token = app.app.state.auth_provider.sign_access_token(app.email, None, "user")
    async with httpx.AsyncClient(
        verify=False,
        base_url=f"https://127.0.0.1:{app.origin.rpartition(':')[2]}",
        headers={"Authorization": f"Bearer {token}"},
    ) as browser:
        response = await browser.request(method, f"/api/v1{path}", **options)
    assert response.is_success, response.text
    return response.json()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_person_uses_an_agent_of_another_instance(
    pair: tuple[Application, Application],  # noqa: F811
    world: World,
    changes: list[RemoteChange],
) -> None:
    a, b = pair
    async with a.app.state.session_factory() as session:
        executor = await create_executor(
            session,
            name="Workshop",
            owner_email=a.email,
            enabled_tools=[],
            enabled_tool_groups=[],
            config={},
        )
        await create_agent(
            session,
            agent_id="gardener",
            owner_email=a.email,
            name="gardener",
            display_name="The gardener",
            description="Knows what grows where.",
            system_prompt="PRIVATE PROMPT",
            status="active",
            execution={"executor_id": executor.executor_id},
            llm_config={"provider_id": "test", "model": "test-model"},
            capabilities={"memory_backend": "mnemory", "guardrails_backend": "none"},
        )
        await session.commit()
    bob = Person(b, a, "gardener")

    # Not shared yet: exactly what a path without an agent answers.
    nothing = await Person(b, a, "nobody").ask("GET", "/agent-card.json")
    before = await bob.ask("GET", "/agent-card.json")
    assert (before.status, before.body) == (nothing.status, nothing.body) and before.status == 404
    assert (await bob.send("m0", "Hello?")).status == 404
    assert (await bob.ask("POST", "/message:send", body=b"nonsense")).status == 404

    # Alice shares through the ordinary route, and bob gets it as an item.
    share = await own_api(a, "POST", "/agents/gardener/shares", json={"grantee_email": b.handle})
    assert (share["grantee_type"], share["grantee_handle"]) == ("remote_person", b.handle)
    again = await own_api(a, "POST", "/agents/gardener/shares", json={"grantee_email": b.handle})
    assert again["grant_id"] == share["grant_id"]
    [listed] = await own_api(a, "GET", "/agents/gardener/shares")
    assert (listed["grant_id"], listed["grantee_handle"]) == (share["grant_id"], b.handle)
    await eventually(lambda: arrived(b, share["grant_id"], "pending"))
    [item] = (await b.ask("GET", "/items"))["items"]
    assert (item["kind"], item["title"]) == ("agent", "The gardener")
    given = await own_api(
        a, "PATCH", "/agents/gardener/federation", json={"returns_documents": True}
    )
    assert given == {"step_profile_id": "system:federation", "returns_documents": True}
    assert await own_api(a, "GET", "/agents/gardener/federation") == given

    answer = await bob.ask("GET", "/agent-card.json")
    assert (answer.status, answer.headers["cache-control"]) == (200, "no-store")
    card = json_format.Parse(answer.body, a2a_pb2.AgentCard())
    assert (card.name, card.description) == ("The gardener", "Knows what grows where.")
    [interface] = card.supported_interfaces
    assert interface.url == f"{a.origin}/a2a/v1/agents/gardener"
    assert b"PRIVATE" not in answer.body and a.email.encode() not in answer.body

    # One exchange: the state while it works, the event when it ended, the result, the file.
    gate = Gate()
    waiting = gate.answer(call("write_deliverable", content="# Beds", title="Plan"))
    world.model.answer = lambda request: (
        [say("See the plan.")] if request.tool_results else waiting(request)
    )
    task = sent_task(await bob.send("m1", "What grows in deep shade?"))
    await gate.until_reached()
    assert (await bob.task(task.id)).status.state == a2a_pb2.TASK_STATE_WORKING
    busy = await bob.send("m2", "Hurry!", contextId=task.context_id)
    assert (busy.status, b"CONTEXT_BUSY" in busy.body) == (409, True)
    gate.opened.set()
    await eventually(
        lambda: any(c.resource is not None and c.resource.status == "ended" for c in changes)
    )
    assert {(c.resource_id, c.recipient_email) for c in changes} == {(task.id, b.email)}
    done = await bob.task(task.id)
    assert done.status.state == a2a_pb2.TASK_STATE_COMPLETED
    assert [part.text for part in done.status.message.parts] == ["See the plan."]
    [artifact] = done.artifacts
    url = artifact.parts[0].url
    assert url.startswith(f"{interface.url}/tasks/{task.id}/files/")
    file = await bob.ask("GET", url.removeprefix(interface.url))
    assert (file.status, file.body) == (200, b"# Beds")
    assert "attachment" in file.headers["content-disposition"]
    repeated = sent_task(await bob.send("m1", "What grows in deep shade?"))
    assert repeated == done and len(world.model.requests) == 2
    changed = await bob.send("m1", "Something else")
    assert (changed.status, b"MESSAGE_CONFLICT" in changed.body) == (409, True)

    # Nobody but bob: no signature, another person, another version of the protocol.
    async with httpx.AsyncClient(verify=False) as browser:
        port = a.origin.rpartition(":")[2]
        base = f"https://127.0.0.1:{port}{bob.path}"
        for path in (f"/tasks/{task.id}", "/agent-card.json", url.removeprefix(interface.url)):
            assert (await browser.get(base + path)).status_code == 401
    carol = Person(b, a, "gardener")
    carol.handle = b.handle.replace("@bob@", "@carol@")
    assert (await carol.ask("GET", f"/tasks/{task.id}")).status == 404
    old = await bob.ask("GET", f"/tasks/{task.id}", headers={})
    assert (old.status, b"VERSION_NOT_SUPPORTED" in old.body) == (400, True)
    wrong = await bob.ask("POST", "/message:send", body=b'{"SYNTHETIC-SECRET')
    assert (wrong.status, b"SECRET" in wrong.body) == (400, False)
    assert (await bob.ask("GET", "/tasks/a2at_unknown")).status == 404

    # A second message in the same context, stopped by bob.
    stopped = Gate()
    world.model.answer = stopped.answer(say("Too late."))
    second = sent_task(await bob.send("m3", "And in winter?", contextId=task.context_id))
    await stopped.until_reached()
    assert (await bob.ask("POST", f"/tasks/{second.id}:cancel")).status == 200

    async def canceled() -> bool:
        return (await bob.task(second.id)).status.state == a2a_pb2.TASK_STATE_CANCELED

    await eventually(canceled)
    stopped.opened.set()
    late = await bob.ask("POST", f"/tasks/{second.id}:cancel")
    assert b"TASK_NOT_CANCELABLE" in late.body
    listed = await bob.ask("GET", f"/tasks?contextId={task.context_id}&includeArtifacts=true")
    page = json_format.Parse(listed.body, a2a_pb2.ListTasksResponse())
    assert [entry.id for entry in page.tasks] == [second.id, task.id]
    assert [len(entry.artifacts) for entry in page.tasks] == [0, 1]

    # Alice reads the conversation in her chat list, marked as a remote person's.
    [chat] = (await own_api(a, "GET", "/conversations?channel=a2a"))["items"]
    assert (chat["title"], chat["context"]["type"]) == (b.handle, "a2a")
    assert chat["context"]["platform_data"]["participant"] == b.handle
    assert (chat["has_unread"], chat["project_assignable"]) == (False, False)

    # Nothing of alice's memories, and nothing written as hers.
    asked_as = {who for path, who, _ in world.mnemory.requests if "/api/" in path}
    assert all(who.endswith("@federated.invalid") for who in asked_as) and len(asked_as) == 1

    # Access ends with the share, for the finished task too, and the last state stays known.
    await own_api(a, "DELETE", f"/agents/gardener/shares/{share['grant_id']}")
    for method, path in (("GET", f"/tasks/{task.id}"), ("GET", "/agent-card.json")):
        assert (await bob.ask(method, path)).status == 404
    assert (await bob.send("m4", "Hello?")).status == 404
    assert (await bob.ask("GET", url.removeprefix(interface.url))).status == 404
    assert await own_api(a, "GET", "/agents/gardener/shares") == []
    await eventually(lambda: arrived(b, share["grant_id"], "revoked"))
    await asyncio.sleep(0)


class _OwnersSide:
    """What :class:`Crew` needs of a controller, for an application of ``pair``."""

    def __init__(self, application: Application) -> None:
        self.app = application.app

    async def do(self, operation: Any) -> Any:
        return await operation

    async def change(self, operation: Any) -> Any:
        async with self.app.state.session_factory() as session:
            result = await operation(session)
            await session.commit()
        return result

    async def add_agent(self, agent_id: str, *_: Any, profile: str, **fields: Any) -> None:
        async def create(session: Any) -> None:
            await create_agent(
                session,
                agent_id=agent_id,
                owner_email=OWNER,
                name=agent_id,
                system_prompt="PRIVATE PROMPT",
                status="active",
                llm_config={"provider_id": "test", "model": "test-model"},
                **fields,
            )

        await self.change(create)
        await self.app.state.remote_agents.set_exposure(
            OWNER, agent_id, step_profile_id=profile, returns_documents=False
        )


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_message_from_elsewhere_runs_under_the_rule_for_it(
    pair: tuple[Application, Application],  # noqa: F811
    world: World,
) -> None:
    a, b = pair
    assert a.email == OWNER
    crew = await Crew.hire(_OwnersSide(a), "home", "isolated")  # type: ignore[arg-type]
    share = await own_api(
        a, "POST", f"/agents/{crew.agent_id}/shares", json={"grantee_email": b.handle}
    )
    await eventually(lambda: arrived(b, share["grant_id"], "pending"))
    bob = Person(b, a, crew.agent_id)
    world.model.answer = script(run_command, DONE)

    async def ask(message_id: str) -> str:
        task = sent_task(await bob.send(message_id, "Which host is this?"))

        async def ended() -> bool:
            return (await bob.task(task.id)).status.state not in {
                a2a_pb2.TASK_STATE_SUBMITTED,
                a2a_pb2.TASK_STATE_WORKING,
            }

        await eventually(ended)
        return a2a_pb2.TaskState.Name((await bob.task(task.id)).status.state)

    # A rule for others leaves bob where the agent always works.
    await crew.set_rules(crew.rule("shared", "isolated"))
    assert await ask("m1") == "TASK_STATE_COMPLETED"
    assert (crew["home"].ran, crew["isolated"].reached) == (["bash"], [])

    crew["home"].reached.clear()
    await crew.set_rules(crew.rule("federated", "isolated"))
    assert await ask("m2") == "TASK_STATE_COMPLETED"
    assert (crew["home"].reached, crew["isolated"].ran) == ([], ["bash"])
