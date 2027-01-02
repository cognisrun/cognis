"""An agent outside Cognis in tests: a small server built with the official ``a2a-sdk``.

It listens on a TLS port of its own and knows nothing of Cognis. The person who uses it is alice
of ``test_federation_two_instances.Application``, with a scripted model behind her own agents.
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import uvicorn
from a2a.client import Client, ClientConfig, create_client
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_jsonrpc_routes, create_rest_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2
from google.protobuf.json_format import MessageToDict
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from tests.unit import test_federation_two_instances as instances
from tests.unit.a2a_client_env import api, raw_api
from tests.unit.a2a_env import World
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import Application, private_database, trust

AGENT_HOST = "agent.example.net"
TOKEN_HOST = "login.example.net"
CARD_PATH = "/.well-known/agent-card.json"

type Work = Callable[[RequestContext, TaskUpdater, EventQueue], Awaitable[None]]


def part(text: str) -> a2a_pb2.Part:
    return a2a_pb2.Part(text=text)


async def begin(context: RequestContext, updater: TaskUpdater, queue: EventQueue) -> None:
    """Accept a message as a task. The SDK wants the task itself first."""
    if context.current_task is None:
        await queue.enqueue_event(
            a2a_pb2.Task(
                id=context.task_id,
                context_id=context.context_id,
                status=a2a_pb2.TaskStatus(state=a2a_pb2.TASK_STATE_SUBMITTED),
            )
        )
    await updater.start_work()


async def answer_at_noon(context: RequestContext, updater: TaskUpdater, queue: EventQueue) -> None:
    """The simplest agent with a task: its result is a text."""
    await begin(context, updater, queue)
    await updater.add_artifact([part("At noon.")], artifact_id="answer")
    await updater.complete()


@dataclass
class Asked:
    """One request that reached the agent."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes = b""


class ExternalAgent(AgentExecutor):
    """The agent. ``work`` is what it does with a message, and tests replace it."""

    def __init__(self, authority: Authority, *, host: str = AGENT_HOST) -> None:
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.host = f"{host}:{self._socket.getsockname()[1]}"
        self.origin = f"https://{self.host}"
        self.work: Work = answer_at_noon
        self.stopped: list[str] = []
        self.asked: list[Asked] = []
        self.messages: list[a2a_pb2.Message] = []
        # Called before a request gets its answer. What it returns is the answer.
        self.before: Callable[[Request], Awaitable[Response | None]] | None = None
        # The same, but the agent does what it was asked for. Nobody gets its own answer.
        self.instead: Callable[[Request], Awaitable[Response | None]] | None = None
        self.card = a2a_pb2.AgentCard(
            name="Timetable",
            description="Knows when trains go.",
            version="3.1",
            provider=a2a_pb2.AgentProvider(organization="Synthetic Railways", url=self.origin),
            supported_interfaces=[
                a2a_pb2.AgentInterface(
                    url=f"{self.origin}/a2a", protocol_binding="HTTP+JSON", protocol_version="1.0"
                )
            ],
            capabilities=a2a_pb2.AgentCapabilities(streaming=True),
            default_input_modes=["text/plain", "application/octet-stream"],
            default_output_modes=["text/plain"],
            skills=[
                a2a_pb2.AgentSkill(
                    id="trains", name="Trains", description="Finds a train.", tags=["trains"]
                )
            ],
        )
        self._handler = DefaultRequestHandler(self, InMemoryTaskStore(), self.card)
        self.routes = Starlette(
            routes=[
                *create_rest_routes(self._handler, path_prefix="/a2a"),
                *create_jsonrpc_routes(self._handler, "/rpc"),
            ]
        )
        certificate = str(authority.issue(host))
        self._server = uvicorn.Server(
            uvicorn.Config(
                self._app,
                interface="asgi3",
                lifespan="off",
                log_config=None,
                ssl_certfile=certificate,
                ssl_keyfile=certificate,
                timeout_keep_alive=75,
            )
        )

    @property
    def card_url(self) -> str:
        return f"{self.origin}{CARD_PATH}"

    def speak_jsonrpc(self) -> None:
        """Offer only the other binding."""
        interface = self.card.supported_interfaces[0]
        interface.url, interface.protocol_binding = f"{self.origin}/rpc", "JSONRPC"

    def sent(self, path: str) -> list[Asked]:
        """The requests whose path ends like this."""
        return [asked for asked in self.asked if asked.path.endswith(path)]

    # --- The agent ---

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.message is not None
        self.messages.append(context.message)
        await self.work(
            context, TaskUpdater(event_queue, context.task_id, context.context_id), event_queue
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        self.stopped.append(str(context.task_id))
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()

    # --- The server ---

    async def _app(self, scope: Any, receive: Any, send: Any) -> None:
        assert scope["type"] == "http"
        body = bytearray()
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        delivered = False

        async def replay() -> Any:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        request = Request(scope, replay)
        self.asked.append(
            Asked(request.method, request.url.path, dict(request.headers), bytes(body))
        )
        response = await self.before(request) if self.before is not None else None
        if response is None and request.url.path == CARD_PATH:
            response = JSONResponse(MessageToDict(self.card))
        if response is None and self.instead is not None:
            response = await self.instead(request)
            if response is not None:
                await self.routes(scope, replay, _nowhere)
        await (response or self.routes)(scope, replay, send)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[ExternalAgent]:
        task = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        try:
            async with asyncio.timeout(30):
                while not self._server.started:
                    assert not task.done(), "the external agent did not start"
                    await asyncio.sleep(0.02)
            yield self
        finally:
            self._server.should_exit = True
            self._server.force_exit = True
            await task
            await self._handler_closed()

    async def _handler_closed(self) -> None:
        for running in list(getattr(self._handler, "_background_tasks", ())):
            running.cancel()


async def _nowhere(message: Any) -> None:
    """Take an answer that nobody gets."""


@dataclass
class TokenServer:
    """Gives out OAuth tokens for client credentials, on an origin of its own."""

    authority: Authority
    client_id: str = "cognis-client"
    client_secret: str = "synthetic-client-secret"
    takes_basic: bool = True
    lifetime: int = 3600
    asked: list[dict[str, Any]] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Replaced by a test in which it lies.
        self.answer = self._give
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.origin = f"https://{TOKEN_HOST}:{self._socket.getsockname()[1]}"
        self.url = f"{self.origin}/oauth/token"
        certificate = str(self.authority.issue(TOKEN_HOST))
        self._server = uvicorn.Server(
            uvicorn.Config(
                self._app,
                interface="asgi3",
                lifespan="off",
                log_config=None,
                ssl_certfile=certificate,
                ssl_keyfile=certificate,
            )
        )

    async def _app(self, scope: Any, receive: Any, send: Any) -> None:
        await self.answer(scope, receive, send)

    async def _give(self, scope: Any, receive: Any, send: Any) -> None:
        request = Request(scope, receive)
        form = {key: values[0] for key, values in parse_qs((await request.body()).decode()).items()}
        basic = request.headers.get("authorization", "").removeprefix("Basic ")
        given = base64.b64decode(basic).decode() if basic else None
        self.asked.append({**form, "basic": given, "path": request.url.path})
        if self.takes_basic:
            allowed = given == f"{self.client_id}:{self.client_secret}"
        else:
            allowed = (form.get("client_id"), form.get("client_secret")) == (
                self.client_id,
                self.client_secret,
            )
        response = JSONResponse({"error": "invalid_client"}, status_code=401)
        if allowed:
            self.tokens.append(f"synthetic-token-{len(self.tokens) + 1}-{time.monotonic_ns()}")
            response = JSONResponse(
                {
                    "access_token": self.tokens[-1],
                    "token_type": "Bearer",
                    "expires_in": self.lifetime,
                }
            )
        await response(scope, receive, send)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[TokenServer]:
        task = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        try:
            async with asyncio.timeout(30):
                while not self._server.started:
                    await asyncio.sleep(0.02)
            yield self
        finally:
            self._server.should_exit = True
            self._server.force_exit = True
            await task


@dataclass
class Setup:
    """Alice's instance and the external agent."""

    app: Application
    agent: ExternalAgent
    world: World
    authority: Authority

    async def preview(self, url: str | None = None, **options: Any) -> Any:
        body = {"url": url or self.agent.card_url}
        return await api(self.app, "POST", "/external-agents/preview", json=body, **options)

    async def add(self, **fields: Any) -> Any:
        """Look at the card and add the agent, as the person does."""
        seen = await self.preview()
        body = {"url": self.agent.card_url, "terms": seen["terms"], **fields}
        return await api(self.app, "POST", "/external-agents", json=body)

    async def ask(self, method: str, path: str, **options: Any) -> Any:
        return await api(self.app, method, f"/external-agents{path}", **options)

    async def answer(self, method: str, path: str, **options: Any) -> httpx.Response:
        return await raw_api(self.app, method, f"/external-agents{path}", **options)

    async def refused(self, method: str, path: str, **options: Any) -> tuple[int, str]:
        response = await self.answer(method, path, **options)
        return response.status_code, response.json()["error"]["code"]


class _ToThisMachine(httpx.AsyncHTTPTransport):
    """Finds every name on this machine, for a client that is no Cognis."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.extensions = {**request.extensions, "sni_hostname": request.url.host}
        request.url = request.url.copy_with(host="127.0.0.1")
        return await super().handle_async_request(request)


class Program:
    """A program outside Cognis that uses an agent here: the official client and a key."""

    def __init__(self, app: Application, agent_id: str, secret: str | None) -> None:
        self.url = f"{app.origin}/a2a/v1/agents/{agent_id}"
        headers = {} if secret is None else {"Authorization": f"Bearer {secret}"}
        self.http = httpx.AsyncClient(
            transport=_ToThisMachine(verify=False),
            headers={"A2A-Version": "1.0", **headers},
            timeout=60,
        )

    async def client(self, **config: Any) -> Client:
        """Read the card with the key and return a client for what it says."""
        return await create_client(
            self.url,
            # Without a choice the official client speaks JSON-RPC only.
            ClientConfig(
                httpx_client=self.http, supported_protocol_bindings=["HTTP+JSON"], **config
            ),
            relative_card_path="/agent-card.json",
        )

    async def say(
        self, text: str, *files: a2a_pb2.Part, wait: bool = True, **ids: str
    ) -> list[a2a_pb2.StreamResponse]:
        """Send a message and return everything that comes back."""
        message = a2a_pb2.Message(
            message_id=ids.pop("message_id", uuid.uuid4().hex),
            role=a2a_pb2.ROLE_USER,
            parts=[part(text), *files],
            **ids,
        )
        request = a2a_pb2.SendMessageRequest(message=message)
        request.configuration.return_immediately = not wait
        client = await self.client(streaming=False)
        return [event async for event in client.send_message(request)]

    async def ask(
        self, method: str = "GET", path: str = "/tasks", **options: Any
    ) -> httpx.Response:
        """Ask for something without the official client."""
        return await self.http.request(method, f"{self.url}{path}", **options)


@asynccontextmanager
async def outside(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Setup]:
    """Run alice's instance and one external agent."""
    authority = Authority(tmp_path)
    monkeypatch.setattr(instances, "HOSTS", (*instances.HOSTS, AGENT_HOST, TOKEN_HOST))
    world = World()
    world.install(monkeypatch)
    trust(monkeypatch, authority)
    for name in ("INTARIS", "MNEMORY"):
        monkeypatch.setenv(f"COGNIS_{name}_URL", f"http://{name.lower()}.example.org")
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "a"))
    monkeypatch.setenv("COGNIS_SHUTDOWN_DRAIN_TIMEOUT_SECONDS", "0.5")
    agent = ExternalAgent(authority)
    async with AsyncExitStack() as stack:
        if backend == "postgres":
            monkeypatch.setenv("DATABASE_URL", await stack.enter_async_context(private_database()))
        await stack.enter_async_context(agent.running())
        app = Application("a", "alice", authority, monkeypatch)
        await stack.enter_async_context(app.running())
        await app.allow_many_requests()
        yield Setup(app, agent, world, authority)
        # The same client as the runtime's, and there also without a federation key.
        await app.app.state.federation.program_client.aclose()


def decoded(message: a2a_pb2.Message) -> dict[str, Any]:
    """A message as JSON, to look at all of it at once."""
    shown: dict[str, Any] = json.loads(json.dumps(MessageToDict(message)))
    return shown
