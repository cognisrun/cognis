"""Lasting API sessions of ``/v1`` callers on Claude Code (Codex: test_harness_codex_chat).

The real route, service, host and binaries; only the model is scripted. A coding client
such as opencode sends its whole history with every request. Each request that goes on
from the last answer of an API session sends only what follows it to the harness;
everything else starts a new session from the whole history.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.inference import router
from cognis.providers.llm.inference_api import InferenceAPIService
from cognis.store.models import HarnessSessionRow
from tests.support.harness_stack import MODEL
from tests.support.scripted_anthropic import call, text, thinking
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_harness_api import LOOKUP, Client
from tests.unit.test_harness_chat import (  # noqa: F401
    World,
    continues,
    conversation,
    pytestmark,
    world,
)
from tests.unit.test_harness_context_run_step import OWNER

OTHER = "other@hooks.test"
SYSTEM = {"role": "system", "content": "You are a coding agent. Be brief."}
Connect = Callable[..., Client]


def _app(world: Any) -> FastAPI:  # noqa: F811
    """The ``/v1`` routes; a test names the caller in headers of its own."""
    app = FastAPI()
    app.state.session_factory = world.factory
    app.state.providers = SimpleNamespace(llm=world.a.llm)
    app.state.inference_api = InferenceAPIService(world.a.llm, world.factory)

    @app.middleware("http")
    async def sign_in(incoming: Request, call_next: Any) -> Any:
        incoming.state.user = AuthenticatedUser(
            email=incoming.headers["x-test-user"], name="Caller", role="user", auth_type="api_key"
        )
        if key := incoming.headers.get("x-test-key"):
            incoming.state.api_key_id = key
        return await call_next(incoming)

    app.include_router(router)
    return app


@pytest.fixture(params=[False, True], ids=["whole", "streamed"])
async def connect(world: World, request: pytest.FixtureRequest) -> AsyncIterator[Connect]:  # noqa: F811
    """Return a client of one caller: user, API token and extra headers."""
    transport = httpx.ASGITransport(app=_app(world))
    clients: list[httpx.AsyncClient] = []

    def connect(user: str = OWNER, key: str | None = "key-1", **headers: str) -> Client:
        http = httpx.AsyncClient(
            transport=transport,
            base_url="http://cognis.test",
            headers={"x-test-user": user, **({"x-test-key": key} if key else {}), **headers},
            timeout=120,
        )
        clients.append(http)
        return Client(http, stream=request.param)

    yield connect
    for http in clients:
        await http.aclose()


class Coder:
    """A client that keeps its history and sends all of it, like opencode."""

    def __init__(self, client: Client, *history: dict[str, Any], model: str) -> None:
        self.client = client
        self.history = list(history)
        self.model = model

    async def ask(self, *new: dict[str, Any], **options: Any) -> dict[str, Any]:
        """Send the history with ``new``; keep both and the answer."""
        self.history += new
        answer = await self.client.ask(*self.history, model=self.model, **options)
        assert "error" not in answer, answer
        message = dict(answer["message"])
        for asked in message.get("tool_calls") or ():
            asked["type"] = "function"
        self.history.append(message)
        return answer

    def results(self) -> list[dict[str, Any]]:
        """Answer every call of the last answer."""
        return [
            {"role": "tool", "tool_call_id": asked["id"], "content": f"result {asked['id']}"}
            for asked in self.history[-1].get("tool_calls") or ()
        ]


def _claude(client: Client, *history: dict[str, Any]) -> Coder:
    return Coder(client, *history, model=f"claude/{MODEL}")


async def _rows(world: Any) -> list[HarnessSessionRow]:  # noqa: F811
    async with world.factory() as db:
        found = await db.scalars(
            sa.select(HarnessSessionRow)
            .where(HarnessSessionRow.conversation_id.is_(None))
            .order_by(HarnessSessionRow.created_at)
        )
        return list(found)


def _sent(exchange: dict[str, Any]) -> list[str]:
    """What an exchange sent to the harness: ``role: text`` per message."""
    lines = []
    for message in exchange["delta"]:
        content = " ".join(block.get("text", "") for block in message["content"])
        lines.append(f"{message['role']}: {content}".strip())
    return lines


async def _loop(world: World, coder: Coder) -> None:  # noqa: F811
    """Three requests with tool calls and thinking, then a question of the person."""
    api = world.api
    api.reply(
        thinking("plan the lookups"), text("Looking."), call("lookup", {"word": "a"}, "toolu_1")
    )
    await coder.ask({"role": "user", "content": "what are a and b"}, tools=[LOOKUP])
    api.reply(thinking("one more"), call("lookup", {"word": "b"}, "toolu_2"))
    await coder.ask(*coder.results(), tools=[LOOKUP])
    api.reply(thinking("both known"), text("Letters."))
    await coder.ask(*coder.results(), tools=[LOOKUP])


async def test_a_coding_loop_sends_only_what_is_new(
    connect: Connect,
    world: World,  # noqa: F811
) -> None:
    api = world.api
    executor = await world.executor()
    coder = _claude(connect(), SYSTEM)
    await _loop(world, coder)
    api.reply(thinking("short"), text("Sure."))
    answer = await coder.ask({"role": "user", "content": "thanks"}, tools=[LOOKUP])
    assert answer["message"]["content"] == "Sure."

    exchanges = executor.exchanges()
    assert [exchange["anchor"] is None for exchange in exchanges] == [True, False, False, False]
    assert _sent(exchanges[0]) == ["user: what are a and b"]
    assert [_sent(exchange) for exchange in exchanges[1:]] == [
        ["tool: result toolu_1"],
        ["tool: result toolu_2"],
        ["user: thanks"],
    ]
    # One session, and the provider can read every earlier request from its cache.
    assert all(map(continues, api.requests, api.requests[1:]))
    assert conversation(api.last) == [
        "user: what are a and b",
        "assistant: [thinking]",
        "assistant: Looking.",
        'call toolu_1: lookup {"word": "a"}',
        "tool toolu_1: result toolu_1",
        "assistant: [thinking]",
        'call toolu_2: lookup {"word": "b"}',
        "tool toolu_2: result toolu_2",
        "assistant: [thinking]",
        "assistant: Letters.",
        "user: thanks",
    ]
    assert "You are a coding agent." in api.last.system
    (row,) = await _rows(world)
    assert row.session_id.startswith("api:")
    assert (row.user_email, row.api_token_id) == (OWNER, "key-1")
    assert executor.uploads() == 0


async def test_the_session_survives_its_executor(
    connect: Connect,
    world: World,  # noqa: F811
) -> None:
    api = world.api
    first = await world.executor()
    coder = _claude(connect(), SYSTEM)
    api.reply(thinking("plan"), text("Looking."), call("lookup", {"word": "a"}, "toolu_1"))
    await coder.ask({"role": "user", "content": "what is a"}, tools=[LOOKUP])
    second = await world.executor("exec-2")
    await world.lose(first)

    api.reply(thinking("known"), text("A letter."))
    await coder.ask(*coder.results(), tools=[LOOKUP])
    (exchange,) = second.exchanges()
    assert exchange["anchor"] is not None
    assert _sent(exchange) == ["tool: result toolu_1"]
    assert second.uploads() == 1
    assert continues(*api.requests)
    assert conversation(api.last)[:2] == ["user: what is a", "assistant: [thinking]"]
    assert len(await _rows(world)) == 1


async def _start(world: World, coder: Coder) -> None:  # noqa: F811
    """One question and one answer with thinking: a session to go on from."""
    world.api.reply(thinking("first thoughts"), text("First."))
    await coder.ask({"role": "user", "content": "one"})


async def test_a_retry_starts_a_new_session(connect: Connect, world: World) -> None:  # noqa: F811
    api = world.api
    executor = await world.executor()
    coder = _claude(connect(), SYSTEM)
    await _start(world, coder)
    api.reply(text("Second."))
    await coder.ask({"role": "user", "content": "two"})
    # The client asks the last question again: the session has answered it already.
    retried = _claude(coder.client, *coder.history[:-1])
    api.reply(text("Second, again."))
    await retried.ask()
    retry = executor.exchanges()[-1]
    assert retry["anchor"] is None
    assert _sent(retry) == ["user: one", "assistant: First.", "user: two"]
    # Earlier answers come without their thinking: only the old session has it.
    assert conversation(api.last) == ["user: one", "assistant: First.", "user: two"]
    assert len(await _rows(world)) == 2

    # Both go on, each in its own session.
    for current, reply in ((coder, "Old session."), (retried, "New session.")):
        api.reply(text(reply))
        await current.ask({"role": "user", "content": "three"})
        assert executor.exchanges()[-1]["anchor"] is not None
        assert _sent(executor.exchanges()[-1]) == ["user: three"]
        assert conversation(api.last)[-3:] == [
            "user: two",
            f"assistant: {current.history[-3]['content']}",
            "user: three",
        ]
    assert len(await _rows(world)) == 2


@pytest.mark.parametrize("change", ["edited", "summary", "system", "tools"])
async def test_another_history_starts_a_new_session(
    connect: Connect,
    world: World,  # noqa: F811
    change: str,
) -> None:
    api = world.api
    executor = await world.executor()
    coder = _claude(connect(), SYSTEM)
    await _start(world, coder)
    history = coder.history
    options: dict[str, Any] = {}
    if change == "edited":
        history = [SYSTEM, {"role": "user", "content": "one, edited"}, *history[2:]]
    elif change == "summary":
        history = [SYSTEM, {"role": "user", "content": "Summary: the person asked one."}]
    elif change == "system":
        history = [{"role": "system", "content": "You are a reviewer."}, *history[1:]]
    else:
        options["tools"] = [LOOKUP]
    api.reply(text("Fresh."))
    changed = _claude(coder.client, *history)
    await changed.ask({"role": "user", "content": "two"}, **options)

    exchange = executor.exchanges()[-1]
    assert exchange["anchor"] is None
    assert _sent(exchange)[-1] == "user: two"
    assert "assistant: [thinking]" not in conversation(api.last)
    assert len(await _rows(world)) == 2
    # The old session keeps its place for its own continuation.
    api.reply(text("Still here."))
    await coder.ask({"role": "user", "content": "two"})
    assert executor.exchanges()[-1]["anchor"] is not None
    assert conversation(api.last)[:2] == ["user: one", "assistant: [thinking]"]


async def test_concurrent_requests_from_one_point(connect: Connect, world: World) -> None:  # noqa: F811
    api = world.api
    executor = await world.executor()
    coder = _claude(connect(), SYSTEM)
    await _start(world, coder)
    first, second = (_claude(coder.client, *coder.history) for _ in range(2))
    released = asyncio.Event()
    api.reply(thinking("held"), text("Held answer."), hold=released)
    api.reply(text("Other answer."))
    held = asyncio.create_task(first.ask({"role": "user", "content": "two"}))
    await asyncio.wait_for(api.streaming.wait(), 30)
    await second.ask({"role": "user", "content": "two"})
    released.set()
    await held

    taken, fresh = sorted(executor.exchanges()[1:], key=lambda item: item["anchor"] is None)
    assert taken["anchor"] is not None and _sent(taken) == ["user: two"]
    assert fresh["anchor"] is None
    assert _sent(fresh) == ["user: one", "assistant: First.", "user: two"]
    assert len(await _rows(world)) == 2
    # Each goes on in the session that gave its answer.
    for current in (first, second):
        api.reply(text("Next."))
        await current.ask({"role": "user", "content": "three"})
        assert executor.exchanges()[-1]["anchor"] is not None
        assert conversation(api.last)[-2:] == [
            f"assistant: {current.history[-3]['content']}",
            "user: three",
        ]
    assert len(await _rows(world)) == 2


async def test_callers_never_share_a_session(connect: Connect, world: World) -> None:  # noqa: F811
    api = world.api
    executor = await world.executor()
    owner = _claude(connect(), SYSTEM)
    await _start(world, owner)
    question = {"role": "user", "content": "two"}
    # The same history from another user, another token of the same user, and the
    # same user with no token.
    for caller in (connect(OTHER), connect(key="key-2"), connect(key=None)):
        api.reply(text("Separate."))
        await _claude(caller, *owner.history).ask(question)
        exchange = executor.exchanges()[-1]
        assert exchange["anchor"] is None
        assert _sent(exchange) == ["user: one", "assistant: First.", "user: two"]
    api.reply(text("Own."))
    await owner.ask(question)
    assert executor.exchanges()[-1]["anchor"] is not None
    rows = await _rows(world)
    assert [(row.user_email, row.api_token_id) for row in rows] == [
        (OWNER, "key-1"),
        (OTHER, "key-1"),
        (OWNER, "key-2"),
        (OWNER, None),
    ]


async def test_a_client_session_header_only_narrows(connect: Connect, world: World) -> None:  # noqa: F811
    api = world.api
    executor = await world.executor()
    coder = _claude(connect(**{"x-session-id": "client-1"}), SYSTEM)
    await _start(world, coder)
    elsewhere = _claude(connect(**{"x-session-id": "client-2"}), *coder.history)
    api.reply(text("Separate."))
    await elsewhere.ask({"role": "user", "content": "two"})
    assert executor.exchanges()[-1]["anchor"] is None
    api.reply(text("Own."))
    await coder.ask({"role": "user", "content": "two"})
    assert executor.exchanges()[-1]["anchor"] is not None


async def test_system_and_developer_messages_of_the_client(
    connect: Connect,
    world: World,  # noqa: F811
) -> None:
    api = world.api
    executor = await world.executor()
    leading = {"role": "developer", "content": "Answer in English."}
    coder = _claude(connect(), SYSTEM, leading)
    await _start(world, coder)
    # Both leading messages are the system prompt.
    assert "You are a coding agent." in api.last.system
    assert "Answer in English." in api.last.system
    assert "Answer in English." not in api.last.dump()

    api.reply(text("Noted."))
    await coder.ask(
        {"role": "system", "content": "The build is red."},
        {"role": "developer", "content": "Prefer small diffs."},
        {"role": "user", "content": "fix it"},
    )
    exchange = executor.exchanges()[-1]
    assert exchange["anchor"] is not None
    assert [message["role"] for message in exchange["delta"]] == ["notice", "notice", "user"]
    assert "The build is red." in api.last.dump()
    assert "Prefer small diffs." in api.last.dump()
    assert continues(*api.requests)
    # The system prompt is unchanged, so the earlier thinking stays valid.
    assert conversation(api.last)[:2] == ["user: one", "assistant: [thinking]"]

    api.reply(text("Done."))
    await coder.ask({"role": "user", "content": "thanks"})
    assert executor.exchanges()[-1]["anchor"] is not None
    assert len(await _rows(world)) == 1
