"""Agents for people on other instances in tests: real applications, scripted surroundings.

The application, its database, the turn scheduler, the agent loop and the clients of Intaris
and Mnemory are real. Only what lies behind the network is replaced: the model is a function,
and Intaris and Mnemory answer from memory. A :class:`Controller` runs in a thread of its own,
so that it can stop like a killed process while another one works on.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Final, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from jose import jwt
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import create_async_engine

import cognis.api.app as app_module
import cognis.store.database as database_module
from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import Caller
from cognis.core.a2a.tasks import A2ATasks, IncomingMessage, TaskView
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.people import remember_person
from cognis.models.config import ModelInfo, ProviderHealth
from cognis.providers.llm.usage_scope import current_usage_execution
from cognis.store.federation_models import A2ATaskRow
from cognis.store.models import Conversation, CoordinationLeaseRow
from cognis.store.queries import (
    create_agent,
    create_artifact_record,
    create_executor,
    create_user,
)
from tests.unit.test_federation_two_instances import private_database

_create_async_engine = database_module.create_async_engine

OWNER = "alice@example.com"
PUBLIC_URL = "https://a.example.org"
THERE = canonicalize_origin("https://b.example.org")
BOB = Caller(THERE, "bob")

Chunk = dict[str, Any]


# ------------------------------------------------------------------------------- model


def say(text: str, *, finish: str | None = None) -> Chunk:
    """A piece of an answer, and with ``finish`` how the model ended."""
    choice: dict[str, Any] = {"delta": {"content": text}}
    if finish is not None:
        choice["finish_reason"] = finish
    return {"choices": [choice]}


def call(name: str, **arguments: Any) -> Chunk:
    """A call of one tool."""
    function = {"name": name, "arguments": json.dumps(arguments)}
    entry = {"index": 0, "id": f"call-{name}-{time.monotonic_ns()}", "type": "function"}
    return {"choices": [{"delta": {"tool_calls": [{**entry, "function": function}]}}]}


@dataclass(frozen=True)
class ModelRequest:
    """What a turn asked the model."""

    messages: list[dict[str, Any]]
    tools: set[str]
    purpose: str | None
    controller: str
    # The tools with their descriptions, as the model got them.
    offered: str = ""

    @property
    def text(self) -> str:
        return json.dumps(self.messages, default=str)

    def said(self, text: str) -> bool:
        """Whether the last message of the person has this in it."""
        return text in str(next(m for m in reversed(self.messages) if m["role"] == "user"))

    @property
    def tool_results(self) -> list[str]:
        """The results of this turn's tools, so far."""
        last = max(i for i, m in enumerate(self.messages) if m["role"] == "user")
        return [str(m["content"]) for m in self.messages[last:] if m["role"] == "tool"]


class Model:
    """Answers what a test scripted and remembers every request."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        # What else a controller wanted from a model, such as a title.
        self.generated: list[str] = []
        self.info = ModelInfo(model_id="test-model")
        # Returns the chunks, or an async iterator of them.
        self.answer: Callable[[ModelRequest], Any] = lambda request: [say("Here you are.")]

    def about(self, text: str) -> list[ModelRequest]:
        """The requests of turns whose conversation contains this text."""
        return [request for request in self.requests if text in request.text]


class _ModelClient:
    """The model as one controller's LLM provider."""

    def __init__(self, model: Model, controller: str) -> None:
        self._model = model
        self._controller = controller
        self.set_artifact_store = lambda store: None
        self.set_reauthorization_observer = lambda observer: None
        self.close = AsyncMock()
        self.aclose = AsyncMock()
        self.clear_inference_limits = AsyncMock(return_value=0)
        self.health = AsyncMock(return_value=ProviderHealth(name="llm", status="healthy"))
        self.resolve_model = AsyncMock(return_value="test-model")
        self.resolve_model_target = AsyncMock(return_value=("test-model", None))
        self.health = AsyncMock(return_value=ProviderHealth(name="llm", status="healthy"))

    async def get_model_info(self, *_: Any, **__: Any) -> ModelInfo:
        return self._model.info

    def count_tokens(self, text: str, model: str | None = None) -> int:
        return len(text) // 4

    def count_messages_tokens(self, messages: Any, *_: Any, **__: Any) -> int:
        return len(str(messages)) // 4

    async def generate(self, messages: Any, *, task_type: str, **_: Any) -> dict[str, Any]:
        """Summarize a conversation. Nothing else asks for a whole answer in these tests."""
        self._model.generated.append(task_type)
        if task_type != "compaction":
            raise ValueError(f"no model is configured for {task_type}")
        return {"choices": [{"message": {"content": "They talked about hydrangeas."}}]}

    async def transcribe(self, audio: bytes, **_: Any) -> Any:
        """Write down the words of a sound."""
        self._model.generated.append("transcription")
        raise ValueError("no model is configured for speech")

    async def stream_generate(self, messages: Any, **options: Any) -> AsyncIterator[Chunk]:
        binding = current_usage_execution.get()
        request = ModelRequest(
            [dict(message) for message in messages],
            {tool["function"]["name"] for tool in options.get("tools") or []},
            binding.purpose if binding else None,
            self._controller,
            json.dumps(options.get("tools") or []),
        )
        self._model.requests.append(request)
        answer = self._model.answer(request)
        if hasattr(answer, "__aiter__"):
            async for chunk in answer:
                yield chunk
        else:
            for chunk in answer:
                yield chunk


# ---------------------------------------------------------------------------- services


class Intaris:
    """The sessions and events that Intaris keeps, for every controller."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self._appends: dict[tuple[str, str], dict[str, Any]] = {}
        self.now = lambda: "2027-01-01T00:00:00+00:00"
        # While set, reading events fails.
        self.unreadable = False
        # Called with "before" and "after", and the events, around everything that is stored.
        self.on_append: Callable[[str, list[dict[str, Any]]], Awaitable[None]] | None = None

    def of_type(self, session_id: str, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events.get(session_id, []) if event["type"] == kind]

    async def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        body = json.loads(request.content or b"null")
        if path == "evaluate":
            # Steps of workflows are judged also where chats of the agent are not.
            return httpx.Response(200, json={"decision": "approve", "call_id": uuid4().hex})
        if path == "intention":
            session_id = body["session_id"]
            if session_id in self.sessions and body.get("policy") is None:
                return httpx.Response(200, json=self.sessions[session_id])
            user = jwt.get_unverified_claims(request.headers["Authorization"].split()[1])["sub"]
            self.sessions[session_id] = {
                **{"user_id": user, "agent_id": "agent", "status": "active"},
                **{"analytics_enabled": True, "guardrails_enabled": False},
                **{"created_at": "2027-01-01T00:00:00Z", "updated_at": "2027-01-01T00:00:00Z"},
                **self.sessions.get(session_id, {}),
                **{key: value for key, value in body.items() if value is not None},
            }
            self.events.setdefault(session_id, [])
            return httpx.Response(200, json=self._acknowledged(session_id))
        if (found := re.fullmatch(r"session/([^/]+)(/events|/status)?", path)) is None:
            return httpx.Response(200, json={"ok": True, "items": [], "servers": [], "tools": []})
        session_id, rest = found.groups()
        if session_id not in self.sessions:
            return httpx.Response(404, json={"detail": "not found"})
        if rest == "/events":
            if request.method == "POST":
                if self.on_append is not None:
                    await self.on_append("before", body)
                result = self._append(session_id, request, body)
                if self.on_append is not None:
                    await self.on_append("after", body)
                return httpx.Response(200, json=result)
            if self.unreadable:
                return httpx.Response(400)
            return httpx.Response(200, json=self._read(session_id, dict(request.url.params)))
        if request.method == "PATCH":
            self.sessions[session_id].update(body)
        return httpx.Response(200, json=self._acknowledged(session_id))

    def _acknowledged(self, session_id: str) -> dict[str, Any]:
        stored = self.sessions[session_id]
        policy = stored.get("policy") or {}
        active = {"version": "hybrid_v1", "profile": policy.get("profile"), **policy}
        return {"ok": True, **stored, "policy": policy, "active_policy": active}

    def _append(self, session_id: str, request: httpx.Request, body: Any) -> dict[str, Any]:
        key = request.url.params.get("idempotency_key")
        if key and (session_id, key) in self._appends:
            return self._appends[session_id, key]
        events = self.events[session_id]
        first = len(events) + 1
        for sent in body:
            events.append({**sent, "seq": len(events) + 1, "ts": sent.get("ts") or self.now()})
        result = {"ok": True, "count": len(body), "first_seq": first, "last_seq": len(events)}
        if key:
            self._appends[session_id, key] = result
        return result

    def _read(self, session_id: str, params: dict[str, str]) -> dict[str, Any]:
        events = list(self.events[session_id])
        last = len(events)
        if "seqs" in params:
            wanted = {int(seq) for seq in params["seqs"].split(",")}
            events = [event for event in events if event["seq"] in wanted]
        if "type" in params:
            events = [event for event in events if event["type"] in params["type"].split(",")]
        limit = int(params.get("limit", 0))
        more = False
        if "before_seq" in params:
            events = [event for event in events if event["seq"] < int(params["before_seq"])]
            more, events = bool(limit) and len(events) > limit, events[-limit:]
        elif "last_n" in params:
            events = events[-int(params["last_n"]) :]
        elif "after_seq" in params:
            events = [event for event in events if event["seq"] > int(params["after_seq"])]
            more, events = bool(limit) and len(events) > limit, events[: limit or None]
        return {"events": events, "last_seq": last, "has_more": more}


class Mnemory:
    """Every request that reached Mnemory: its path, whose memories, and what it says."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str]] = []
        self.unavailable = False

    async def answer(self, request: httpx.Request) -> httpx.Response:
        claims = jwt.get_unverified_claims(request.headers["Authorization"].split()[1])
        body = request.content.decode()
        self.requests.append((request.url.path, claims["sub"], body))
        if self.unavailable:
            return httpx.Response(503)
        if request.url.path == "/api/recall":
            who = "alice" if claims["sub"] == OWNER else "the remote person"
            return httpx.Response(
                200,
                json={
                    "session_id": f"mem-{claims['sub']}",
                    "instructions": "Use memory.",
                    "core_memories": f"A secret of {who}.",
                    "search_results": [],
                },
            )
        return httpx.Response(200, json={"status": "accepted", "results": []})


@dataclass
class World:
    """What the controllers of a test share."""

    model: Model = field(default_factory=Model)
    intaris: Intaris = field(default_factory=Intaris)
    mnemory: Mnemory = field(default_factory=Mnemory)

    def install(self, monkeypatch: pytest.MonkeyPatch, redis_url: str = "") -> None:
        """Replace what lies behind the network for every application created from now on."""
        for name, value in {
            "COGNIS_INTARIS_URL": "http://intaris.example.org",
            "COGNIS_MNEMORY_URL": "http://mnemory.example.org",
            "COGNIS_DEFAULT_GUARDRAILS_BACKEND": "none",
            "COGNIS_SERVE_UI": "false",
            "COGNIS_REDIS_URL": redis_url,
        }.items():
            monkeypatch.setenv(name, value)
        build = app_module.build_provider_registry

        def providers(config: Any, *arguments: Any, **options: Any) -> Any:
            registry = build(config, *arguments, **options)
            registry.llm = _ModelClient(self.model, config.controller_id)
            for provider, service in (
                (registry.guardrails, self.intaris),
                (registry.memory, self.mnemory),
            ):
                while not hasattr(provider, "client"):
                    provider = provider._intaris
                provider.client = httpx.AsyncClient(
                    base_url="http://service.example.org",
                    transport=httpx.MockTransport(service.answer),
                )
            return registry

        monkeypatch.setattr(app_module, "build_provider_registry", providers)


# ------------------------------------------------------------------------- controllers


class Controller:
    """One controller process of an instance: an application on an event loop of its own."""

    def __init__(self, name: str, url: str, data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        for key, value in {
            "COGNIS_CONTROLLER_ID": name,
            "COGNIS_DATA_DIR": str(data),
            "COGNIS_PUBLIC_BASE_URL": PUBLIC_URL,
            "DATABASE_URL": url,
        }.items():
            monkeypatch.setenv(key, value)
        self.name = name
        # What the process does with the database: connections in use, and being opened.
        self._in_use: set[Any] = set()
        self._opening = 0
        monkeypatch.setattr(database_module, "create_async_engine", self._create_engine)
        self.app = app_module.create_app()
        self._loop = asyncio.new_event_loop()
        self._ready: concurrent.futures.Future[None] = concurrent.futures.Future()
        self._leave = asyncio.Event()
        self._lifespan = self._loop.create_task(self._live())
        self._start_thread()
        self._ready.result(timeout=90)

    def _create_engine(self, *arguments: Any, **options: Any) -> Any:
        # Listen before the first connection, which iterates over the listeners.
        created = _create_async_engine(*arguments, **options)
        engine = created.sync_engine
        event.listen(engine, "do_connect", lambda *_: self._open(1))
        event.listen(engine, "connect", lambda *_: self._open(-1))
        event.listen(engine, "checkout", lambda _, record, __: self._in_use.add(record))
        event.listen(engine, "checkin", lambda _, record: self._in_use.discard(record))
        return created

    def _open(self, change: int) -> None:
        self._opening = max(0, self._opening + change)

    def _start_thread(self) -> None:
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    async def _live(self) -> None:
        try:
            async with self.app.router.lifespan_context(self.app):
                self._ready.set_result(None)
                await self._leave.wait()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            raise

    async def do[T](self, operation: Awaitable[T]) -> T:
        """Do something in this process."""

        async def run() -> T:
            return await operation

        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(run(), self._loop))

    async def crash(self) -> None:
        """Stop as if the process was killed: nothing is finished, released or cleaned up.

        Only between database transactions, because a killed process would lose the locks of
        an open one, while this process keeps them.
        """

        # A cancelled connection attempt never reports its end, so do not wait for ever.
        latest = self._loop.time() + 3

        def stop() -> None:
            if (self._in_use or self._opening) and self._loop.time() < latest:
                self._loop.call_later(0.001, stop)
            else:
                self._loop.stop()

        self._loop.call_soon_threadsafe(stop)
        await asyncio.to_thread(self._thread.join)

    def close(self) -> None:
        """Shut down, also after a crash, so that nothing is left behind the test."""
        crashed = not self._thread.is_alive()
        if crashed:
            self._start_thread()
        self._loop.call_soon_threadsafe(self._leave.set)
        waiting = asyncio.run_coroutine_threadsafe(_result(self._lifespan), self._loop)
        try:
            waiting.result(timeout=60)
        except Exception:
            # A killed process does not shut down, so how this one does it proves nothing.
            if not crashed:
                raise
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()
            self._loop.close()

    @property
    def tasks(self) -> A2ATasks:
        tasks: A2ATasks = self.app.state.a2a_tasks
        return tasks

    # --- What people do ---

    async def send(self, agent: str, message: IncomingMessage, caller: Caller = BOB) -> TaskView:
        return await self.do(self.tasks.send(caller, agent, message))

    async def get(self, agent: str, task_id: str, caller: Caller = BOB) -> TaskView:
        return await self.do(self.tasks.get(caller, agent, task_id))

    async def rows(self, model: Any, *where: Any) -> list[Any]:
        async def read() -> list[Any]:
            async with self.app.state.session_factory() as session:
                return list((await session.scalars(select(model).where(*where))).all())

        return await self.do(read())

    async def change(self, operation: Callable[[Any], Awaitable[Any]]) -> Any:
        """Change the database in one transaction."""

        async def write() -> Any:
            async with self.app.state.session_factory() as session:
                result = await operation(session)
                await session.commit()
                return result

        return await self.do(write())

    async def make_file(self, agent_id: str, revises: str | None = None) -> str:
        """Store a file as a tool of the agent makes it in its only conversation.

        ``revises`` is the first revision, which this one follows.
        """
        file_id = f"art_{uuid4().hex}"
        store = self.app.state.artifact_store
        await store.async_save("artifacts", file_id, "a.csv", b"a,b", "text/csv")

        async def record(session: Any) -> None:
            chat = select(Conversation.conversation_id).where(Conversation.agent_id == agent_id)
            await create_artifact_record(
                session,
                artifact_id=file_id,
                namespace="artifacts",
                object_id=file_id,
                filename="a.csv",
                owner_email=OWNER,
                purpose="tool_output",
                kind="file",
                mime_type="text/csv",
                size_bytes=3,
                status="saved",
                conversation_id=await session.scalar(chat),
                message_role="assistant",
                lineage_id=revises,
                revision=2 if revises else 1,
                supersedes_artifact_id=revises,
            )

        await self.change(record)
        return file_id

    async def add_agent(
        self,
        agent_id: str,
        *people: Caller,
        profile: str | None = None,
        documents: bool = False,
        **fields: Any,
    ) -> str:
        """Create an agent of alice and open it to these people."""

        async def create(session: Any) -> list[str]:
            executor = await create_executor(
                session,
                name=f"executor of {agent_id}",
                owner_email=OWNER,
                enabled_tools=[],
                enabled_tool_groups=[],
                config={},
            )
            values = {
                "name": agent_id,
                "status": "active",
                "system_prompt": "You are the gardener. PRIVATE PROMPT",
                "execution": {"executor_id": executor.executor_id},
                "llm_config": {"provider_id": "test", "model": "test-model"},
                "capabilities": {"memory_backend": "mnemory", "guardrails_backend": "none"},
                **fields,
            }
            await create_agent(session, agent_id=agent_id, owner_email=OWNER, **values)
            refs = []
            for person in people:
                instance_id = await ensure_instance(session, person.origin)
                row = await remember_person(session, instance_id, person.username)
                refs.append(row.principal_id)
            return refs

        agents = self.app.state.remote_agents
        for ref in await self.change(create):
            await self.do(agents.share(OWNER, agent_id, ref))
        if profile is not None or documents:
            await self.do(
                agents.set_exposure(
                    OWNER, agent_id, step_profile_id=profile, returns_documents=documents
                )
            )
        return agent_id

    async def ended(self, agent: str, task_id: str, caller: Caller = BOB) -> TaskView:
        """Wait until a task ended, and return it as the person sees it."""
        async with asyncio.timeout(40):
            while (view := await self.get(agent, task_id, caller)).state in OPEN:
                await asyncio.sleep(0.05)
        return view

    async def task(self, task_id: str) -> A2ATaskRow:
        [row] = await self.rows(A2ATaskRow, A2ATaskRow.task_id == task_id)
        return row


class KeyController(Controller):
    """The same, but the callers are programs with an access key, and not people.

    Tests go on naming them after people. Each has a key of its own for every agent.
    """

    programs: ClassVar[dict[tuple[str, str], KeyCaller]] = {}

    async def add_agent(
        self,
        agent_id: str,
        *people: Caller,
        profile: str | None = None,
        documents: bool = False,
        **fields: Any,
    ) -> str:
        await super().add_agent(agent_id, **fields)
        keys = self.app.state.access_keys
        for person in people:
            issued = await self.do(
                keys.issue(
                    OWNER,
                    agent_id,
                    name=person.username,
                    step_profile_id=profile,
                    returns_documents=documents,
                )
            )
            await self.do(keys.show(OWNER, agent_id, issued.access_key_id))
            self.programs[agent_id, person.username] = KeyCaller(issued.access_key_id)
        return agent_id

    @property
    def tasks(self) -> A2ATasks:
        return cast(A2ATasks, _AsProgram(super().tasks))


class _AsProgram:
    """The tasks of a controller, asked by the programs that stand for people."""

    _ASKED: Final = {"send", "get", "cancel", "list_tasks", "read_file"}

    def __init__(self, tasks: A2ATasks) -> None:
        self.__dict__["_tasks"] = tasks

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._tasks, name)
        if name not in self._ASKED:
            return found

        def ask(person: Caller, agent_id: str, *arguments: Any, **options: Any) -> Any:
            nobody = KeyCaller("fak_" + "0" * 32)
            program = KeyController.programs.get((agent_id, person.username), nobody)
            return found(program, agent_id, *arguments, **options)

        return ask

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._tasks, name, value)


OPEN = ("submitted", "working")


async def _result(task: asyncio.Task[None]) -> None:
    await task


def message(message_id: str, text: str = "What grows in the shade?", **ids: str) -> IncomingMessage:
    return IncomingMessage(message_id=message_id, text=text, **ids)


@dataclass
class Instance:
    """One instance, with as many controllers as a test starts."""

    world: World
    url: str
    # Starts one more controller, with its name.
    launch: Callable[[str], Controller]
    controllers: list[Controller] = field(default_factory=list)

    @property
    def one(self) -> Controller:
        return self.controllers[0]

    @property
    def two(self) -> Controller:
        return self.controllers[1]

    def start(self) -> None:
        self.controllers.append(self.launch(f"controller-{len(self.controllers) + 1}"))

    async def take_over(self) -> None:
        """Start another controller once the leases of the crashed one ran out."""
        engine = create_async_engine(self.url)
        async with engine.begin() as connection:
            past = datetime.now(UTC) - timedelta(minutes=1)
            await connection.execute(update(CoordinationLeaseRow).values(lease_expires_at=past))
        await engine.dispose()
        await asyncio.to_thread(self.start)


@contextmanager
def instance(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    redis_url: str = "",
    controller: type[Controller] = Controller,
) -> Iterator[Instance]:
    """Run one instance with one controller and the account of alice."""
    world = World()
    world.install(monkeypatch, redis_url)
    no_network(monkeypatch)
    with asyncio.Runner() as runner:
        database = private_database() if backend == "postgres" else None
        url = (
            runner.run(database.__aenter__())
            if database
            else f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}"
        )
        running = Instance(
            world, url, lambda name: controller(name, url, tmp_path / "data", monkeypatch)
        )
        try:
            running.start()
            runner.run(
                running.one.change(lambda s: create_user(s, OWNER, "Alice", "!", role="user"))
            )
            yield running
        finally:
            for started in running.controllers:
                started.close()
            if database:
                runner.run(database.__aexit__(None, None, None))


def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let no name of another instance resolve, so that its events wait in the outbox."""
    resolve = socket.getaddrinfo

    def look_up(host: Any, *arguments: Any, **options: Any) -> Any:
        if isinstance(host, str) and host.endswith(".example.org"):
            raise socket.gaierror(socket.EAI_NONAME, "synthetic")
        return resolve(host, *arguments, **options)

    monkeypatch.setattr(socket, "getaddrinfo", look_up)


def fast_takeover(monkeypatch: pytest.MonkeyPatch) -> None:
    """Look often for turns whose controller stopped. See ``Instance.take_over``."""
    runtime = "cognis.core.direct_turn_runtime"
    monkeypatch.setattr(f"{runtime}.DIRECT_TURN_RECOVERY_INTERVAL_SECONDS", 0.5)
    monkeypatch.setattr(f"{runtime}.INTARIS_TAKEOVER_QUARANTINE_SECONDS", 0.0)


class Gate:
    """Holds a model's answer until the test opens it, on whatever loop it runs."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.opened = threading.Event()

    async def wait(self) -> None:
        """Called by the model."""
        self.reached.set()
        while not self.opened.is_set():
            await asyncio.sleep(0.02)

    async def until_reached(self) -> None:
        """Called by the test."""
        assert await asyncio.to_thread(self.reached.wait, 40), "the model was not asked"

    def answer(self, *chunks: Chunk) -> Callable[[ModelRequest], AsyncIterator[Chunk]]:
        """Script a model that says this once the gate opens."""

        async def stream(_: ModelRequest) -> AsyncIterator[Chunk]:
            await self.wait()
            for chunk in chunks:
                yield chunk

        return stream
