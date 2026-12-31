"""An agent on one application and the person it talks to on another one."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import func, select

from cognis.core.federation.identity import parse_handle
from cognis.core.federation.transport import FederationResponse
from cognis.store.models import (
    AppChannelDeliveryRow,
    ChannelDeliveryOutboxRow,
    ChannelInboundLedgerRow,
    ManagedChannelBinding,
)
from cognis.store.queries import create_executor, get_agent
from tests.unit.federation_documents_env import Person
from tests.unit.scripted_services import Chunk, ModelRequest, Services, call, say
from tests.unit.test_federation_two_instances import Application

TITLE = "A present"
OBJECTIVE = "Help bob pick a present. PRIVATE OBJECTIVE"
GREETING = "Hello bob, what does she like?"


async def soon(condition: Callable[[], Awaitable[bool]]) -> None:
    """Wait for what an agent does. Its turns take seconds, and asking costs both instances."""
    async with asyncio.timeout(60):
        while not await condition():
            await asyncio.sleep(0.7)  # Within the limit of requests per person.


def use(request: ModelRequest, name: str, **arguments: Any) -> list[Chunk]:
    """Call a tool, through the discovery bridge if the model does not see it directly."""
    if name in request.tools:
        return [call(name, **arguments)]
    return [call("call_tool", tool=f"builtin:{name}", arguments=arguments)]


class Talk:
    """Alice's agent on one instance talks to bob, who lives on another one."""

    def __init__(self, services: Services, alice: Person, bob: Person) -> None:
        self.alice = alice
        self.bob = bob
        self.services = services
        self.expires_at = datetime.now(UTC) + timedelta(days=2)
        self.allowed_tools: list[str] = []
        # What the search found last, which another turn can use without a new search.
        self.target_ref = ""
        self.skip_search = False
        # The chat that alice's agent has to close.
        self.closing: str | None = None
        # What the tools told alice's agent in its last turn.
        self.results: list[str] = []
        # What the agent says in the chat with bob, for each request to the model.
        self.agent: Callable[[ModelRequest], list[Chunk]] = lambda _: [say(GREETING)]
        services.model.answer = self._answer

    def _answer(self, request: ModelRequest) -> list[Chunk]:
        if "agent_conversation_complete" in request.tools:
            return self.agent(request)
        results = self.results = request.tool_results
        if self.closing is not None:
            if results:
                return [say("It is closed.")]
            return use(request, "agent_conversation_close", conversation_id=self.closing)
        searches = 0 if self.skip_search else 1
        if len(results) > searches:
            return [say("I asked him.")]
        if len(results) < searches:
            return use(request, "search_channel_targets", query=self.bob.handle)
        if searches:
            found = re.search(r'target_ref\\*"\s*:\s*\\*"([^"\\]+)', results[0])
            assert found, results[0]
            self.target_ref = found[1]
        return use(
            request,
            "agent_conversation_create_channel",
            target_ref=self.target_ref,
            agent_id=self.alice.agent_id,
            title=TITLE,
            objective=OBJECTIVE,
            initial_message="Ask him what she likes. PRIVATE INSTRUCTION",
            allowed_tools=self.allowed_tools,
            expires_at=self.expires_at.isoformat(),
        )

    @property
    def owner_home(self) -> Application:
        return self.alice.home

    @property
    def requests(self) -> list[ModelRequest]:
        """What the agent's turns in the chat asked the model."""
        return [
            request
            for request in self.services.model.requests
            if "agent_conversation_complete" in request.tools
        ]

    async def prepare(self) -> Talk:
        async with self.owner_home.app.state.session_factory() as session:
            executor = await create_executor(
                session,
                name="alice's computer",
                owner_email=self.alice.email,
                enabled_tools=[],
                enabled_tool_groups=[],
                config={},
            )
            agent = await get_agent(session, self.alice.agent_id)
            assert agent is not None
            agent.execution = {"executor_id": executor.executor_id}
            agent.llm_config = {"provider_id": "test", "model": "test-model"}
            agent.capabilities = {"memory_backend": "none", "guardrails_backend": "none"}
            await session.commit()
        return self

    # --- What alice does ---

    async def start(self) -> str:
        """Let alice ask her agent for the chat, and return its ID once it exists."""
        before = {binding.binding_id for binding in await self.bindings()}
        await self.tell_agent(f"Start a managed chat with {self.bob.handle}.")

        async def started() -> bool:
            return {binding.binding_id for binding in await self.bindings()} > before

        await soon(started)
        [new] = {binding.binding_id for binding in await self.bindings()} - before
        return new

    async def close(self, binding_id: str) -> None:
        """Let alice ask her agent to close a chat, and wait until it is."""
        self.closing, self.results = (await self.binding(binding_id)).link_id, []
        await self.tell_agent("Close that chat.")

        async def closed() -> bool:
            return bool(self.results)

        await soon(closed)
        assert '"status": "closed"' in self.results[0].replace("\\", ""), self.results
        self.closing = None

    async def tell_agent(self, text: str) -> None:
        key = uuid4().hex
        await self.alice.ask(
            "PUT",
            f"/chat/v2/conversations/{self.alice.conversation_id}/messages/{key}",
            json={"client_message_id": key, "content": text},
        )

    async def bindings(self) -> list[ManagedChannelBinding]:
        return await self.rows(ManagedChannelBinding)

    async def binding(self, binding_id: str) -> ManagedChannelBinding:
        [row] = [row for row in await self.bindings() if row.binding_id == binding_id]
        return row

    async def rows(self, model: Any) -> list[Any]:
        async with self.owner_home.app.state.session_factory() as session:
            return list((await session.scalars(select(model))).all())

    async def counts(self) -> tuple[int, int, int]:
        """Messages that alice's agent sent, replies that arrived, and turns of the agent."""
        async with self.owner_home.app.state.session_factory() as session:
            sent = await session.scalar(
                select(func.count())
                .select_from(AppChannelDeliveryRow)
                .join(ChannelDeliveryOutboxRow)
                .where(AppChannelDeliveryRow.published_at.is_not(None))
            )
            received = await session.scalar(
                select(func.count()).select_from(ChannelInboundLedgerRow)
            )
        return sent or 0, received or 0, len(self.requests)

    # --- What bob does ---

    async def receive(self, binding_id: str, *, accept: bool = True) -> str:
        """Wait for the invitation, accept it, and return the ID that the chat has here."""

        async def published() -> bool:
            return (await self.binding(binding_id)).federation_version > 0

        await soon(published)  # The agent writes the first message in a turn of its own.
        return await self.bob.receive(binding_id, accept=accept)

    async def view(self, item_id: str, person: Person | None = None) -> dict[str, Any]:
        shown: dict[str, Any] = await (person or self.bob).ask("GET", f"/app-contacts/{item_id}")
        return shown

    async def reply(self, item_id: str, text: str, key: str | None = None) -> httpx.Response:
        return await self.bob.call(
            "POST",
            f"/app-contacts/{item_id}/replies",
            json={"content": text, "client_message_id": key or uuid4().hex},
        )

    async def says(self, item_id: str) -> list[tuple[str, str]]:
        """The messages as bob sees them, each with its direction."""
        messages = (await self.view(item_id))["messages"]
        return [(message["direction"], message["content"]) for message in messages]

    async def until_says(self, item_id: str, *messages: tuple[str, str]) -> None:
        async def shown() -> bool:
            return await self.says(item_id) == list(messages)

        await soon(shown)

    async def ask_directly(
        self, method: str, target: str, body: Any = None, person: Person | None = None
    ) -> FederationResponse:
        """Send what bob's instance could send for a person, whatever it believes itself."""
        asker = person or self.bob
        client = asker.home.federation.runtime.client
        return await client.request(
            self.owner_home.origin,
            method,
            f"/federation/v1/channels/{target}",
            subject=parse_handle(asker.handle),
            body=b"" if body is None else json.dumps(body).encode(),
            headers={} if body is None else {"Content-Type": "application/json"},
            max_response_bytes=1024 * 1024,
        )
