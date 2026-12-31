"""People and agents of one instance who use an agent of another one, in tests.

Alice shares her gardener on instance A with bob on instance B. Both are complete
applications (``test_federation_two_instances``) in the scripted :class:`World` of
``a2a_env``. Bob uses only the API that his browser uses.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
from sqlalchemy import select

from cognis.store.federation_models import A2ARemoteTaskRow
from cognis.store.models import (
    Conversation,
    DirectTurnRequestRow,
    FollowUpIntentRow,
    ManagedConversationLink,
)
from cognis.store.queries import create_agent, create_artifact_record, create_executor
from tests.unit.a2a_env import Chunk, ModelRequest, World
from tests.unit.test_federation_two_instances import Application, arrived, eventually

GARDENER_PROMPT = "You are the gardener. PRIVATE PROMPT OF ALICE"
HELPER_PROMPT = "You help bob. PRIVATE PROMPT OF BOB"


async def add_agent(
    app: Application, agent_id: str, prompt: str, *, owner: str | None = None, **fields: Any
) -> None:
    """Create an agent of the application's person, or of somebody else there."""
    owner = owner or app.email
    async with app.app.state.session_factory() as session:
        executor = await create_executor(
            session,
            name=f"executor of {agent_id}",
            owner_email=owner,
            enabled_tools=[],
            enabled_tool_groups=[],
            config={},
        )
        await create_agent(
            session,
            agent_id=agent_id,
            owner_email=owner,
            name=agent_id,
            system_prompt=prompt,
            status="active",
            execution={"executor_id": executor.executor_id},
            llm_config={"provider_id": "test", "model": "test-model"},
            capabilities={"memory_backend": "none", "guardrails_backend": "none"},
            **fields,
        )
        await session.commit()


async def api(
    app: Application, method: str, path: str, *, status: int | None = None, **options: Any
) -> Any:
    """Use an instance's own API as its person, and expect that it works, or this status."""
    response = await raw_api(app, method, path, **options)
    works = response.is_success if status is None else response.status_code == status
    assert works, (response.status_code, response.text)
    return response.json() if response.content else None


async def raw_api(
    app: Application, method: str, path: str, *, token: str | None = None, **options: Any
) -> httpx.Response:
    """Use an instance's own API as its person, or with the token of somebody else."""
    token = token or app.app.state.auth_provider.sign_access_token(app.email, None, "user")
    async with httpx.AsyncClient(
        verify=False,
        base_url=f"https://127.0.0.1:{app.origin.rpartition(':')[2]}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    ) as browser:
        return await browser.request(method, f"/api/v1{path}", **options)


async def keep_file(app: Application, name: str, content: bytes, agent_id: str) -> str:
    """Store a file that one of the person's agents made. Returns its artifact ID."""
    store = app.app.state.artifact_store
    artifact_id = store.generate_id("art")
    await store.async_save(
        "artifacts", artifact_id, name, content, "text/plain", owner_email=app.email
    )
    async with app.app.state.session_factory() as session:
        await create_artifact_record(
            session,
            artifact_id=artifact_id,
            namespace="artifacts",
            object_id=artifact_id,
            filename=name,
            owner_email=app.email,
            owner_agent_id=agent_id,
            purpose="agent_published",
            kind="file",
            mime_type="text/plain",
            size_bytes=len(content),
            status="attached",
        )
        await session.commit()
    return str(artifact_id)


async def share_gardener(a: Application, b: Application, *, documents: bool = True) -> str:
    """Let alice share her gardener with bob, and bob accept it. Returns the grant's ID."""
    await add_agent(a, "gardener", GARDENER_PROMPT, display_name="Travel")
    share = await api(a, "POST", "/agents/gardener/shares", json={"grantee_email": b.handle})
    if documents:
        await api(a, "PATCH", "/agents/gardener/federation", json={"returns_documents": True})
    await eventually(lambda: arrived(b, share["grant_id"], "pending"))
    item = (await b.ask("GET", "/items"))["items"][0]
    # Nobody can use what waits for a decision.
    assert item["agent_id"] is None
    await b.ask("POST", f"/items/{item['item_id']}/accept")
    return str(share["grant_id"])


async def usable_agent(b: Application) -> str:
    """Return what bob's browser offers for a new chat."""
    [item] = (await b.ask("GET", "/items?kind=agent&status=accepted"))["items"]
    assert item["available"]
    return str(item["agent_id"])


class Chat:
    """A chat of bob, used like his browser uses it."""

    def __init__(self, app: Application, conversation: dict[str, Any]) -> None:
        self.app = app
        self.conversation = conversation
        self.id = str(conversation["conversation_id"])
        self._path = f"/chat/v2/conversations/{self.id}"

    @classmethod
    async def start(cls, app: Application, agent_id: str) -> Chat:
        """Start a new chat with an agent."""
        body = {"agent_id": agent_id, "context": {"type": "web"}}
        return cls(app, await api(app, "POST", "/conversations", json=body))

    async def send(self, content: str, *attachments: dict[str, Any], **options: Any) -> Any:
        body = {
            "client_message_id": uuid.uuid4().hex,
            "content": content,
            "attachments": list(attachments),
        }
        path = f"{self._path}/messages/{uuid.uuid4().hex}"
        return await api(self.app, "PUT", path, json=body, **options)

    async def attach(self, filename: str, content: bytes, media_type: str) -> dict[str, Any]:
        """Upload a file and return what the browser sends with the message."""
        stored = await api(
            self.app, "POST", "/artifacts/upload", files={"file": (filename, content, media_type)}
        )
        keys = ("artifact_id", "kind", "mime_type", "filename", "size_bytes")
        return {key: stored[key] for key in keys}

    async def stop(self) -> None:
        await api(
            self.app,
            "POST",
            f"{self._path}/cancel",
            json={"client_txn_id": uuid.uuid4().hex},
        )

    async def retry(self, turn_id: str) -> None:
        await api(
            self.app,
            "POST",
            f"{self._path}/turns/{turn_id}/retry",
            json={"client_txn_id": uuid.uuid4().hex},
        )

    async def items(self) -> list[dict[str, Any]]:
        """Return the messages that bob sees."""
        snapshot = await api(self.app, "GET", f"{self._path}/snapshot")
        return [item for item in snapshot["timeline"]["items"] if item["kind"] == "message"]

    async def said(self, role: str) -> list[str]:
        return [item["content"] for item in await self.items() if item["role"] == role]

    async def turns(self) -> list[DirectTurnRequestRow]:
        found = await rows(self.app, DirectTurnRequestRow, conversation_id=self.id)
        # SQLite notes the time in whole seconds, and two turns fit into one.
        return sorted(found, key=lambda turn: turn.admission_order)

    async def idle(self) -> DirectTurnRequestRow:
        """Wait until every turn ended, and return the last one."""

        async def ended() -> bool:
            return all(
                turn.status in {"completed", "failed", "cancelled"} for turn in await self.turns()
            )

        await settled(ended)
        return (await self.turns())[-1]

    async def messages_to_agent(self) -> list[A2ARemoteTaskRow]:
        return await rows(self.app, A2ARemoteTaskRow, local_conversation_id=self.id)


async def rows(app: Application, model: Any, **where: Any) -> list[Any]:
    """Read rows of an instance, the oldest first."""
    async with app.app.state.session_factory() as session:
        found = await session.scalars(select(model).filter_by(**where).order_by(model.created_at))
        return list(found.all())


async def link_of(app: Application) -> ManagedConversationLink:
    [link] = await rows(app, ManagedConversationLink)
    return link


async def conversations(app: Application, **where: Any) -> list[Conversation]:
    return await rows(app, Conversation, **where)


async def notices(app: Application) -> list[FollowUpIntentRow]:
    return await rows(app, FollowUpIntentRow)


def by_agent(gardener: Any, helper: Any) -> Any:
    """Script both agents: alice's gardener and bob's own helper."""

    def answer(request: ModelRequest) -> Any:
        return (gardener if GARDENER_PROMPT in request.text else helper)(request)

    return answer


def asked(world: World, prompt: str) -> list[ModelRequest]:
    """The requests that an agent with this prompt made to the model."""
    return [request for request in world.model.requests if prompt in request.text]


def last_result(request: ModelRequest) -> Any:
    """Parse the last tool result of a turn, without its frame."""
    from cognis.core.untrusted_content import unwrap_untrusted_tool_output

    return json.loads(unwrap_untrusted_tool_output(request.tool_results[-1]))


async def settled(condition: Any) -> None:
    """Wait for something that takes a few turns."""
    async with asyncio.timeout(60):
        while not await condition():
            await asyncio.sleep(0.05)


__all__ = ["Chunk"]
