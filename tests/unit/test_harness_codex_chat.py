"""Chats on Codex: the real agent loop, executor host and app-server.

The counterpart of ``test_harness_chat.py``; only the model is scripted. Point
``COGNIS_TEST_CODEX_PATH`` at a directory with the unpacked ``codex-app-server``.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp import web
from litellm.llms.chatgpt import common_utils as chatgpt

from cognis.core.agent_loop import StepInterrupted
from cognis.providers.llm.availability import InferenceAvailability
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.litellm import _oauth_token_secret_name
from cognis.store.models import LLMProvider
from tests.support.harness_stack import Executor, Stack
from tests.support.scripted_anthropic import ScriptedAnthropic
from tests.support.scripted_anthropic import text as anthropic_text
from tests.support.scripted_responses import Request, ScriptedResponses, call, reasoning, text
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_harness_api import LOOKUP, Client
from tests.unit.test_harness_api_sessions import SYSTEM as API_SYSTEM
from tests.unit.test_harness_api_sessions import Coder
from tests.unit.test_harness_api_sessions import _app as api_app
from tests.unit.test_harness_api_sessions import _rows as api_rows
from tests.unit.test_harness_api_sessions import _sent as sent
from tests.unit.test_harness_chat import BACKUP_MODEL, add_ordinary_provider
from tests.unit.test_harness_chat import conversation as anthropic_conversation
from tests.unit.test_harness_codex import _ROOT, _no_internet, _processes, _token  # noqa: F401
from tests.unit.test_harness_codex import pytestmark as _needs_codex
from tests.unit.test_harness_context_run_step import OWNER, Chat, Router, _compact

pytestmark = [pytest.mark.asyncio, _needs_codex]

MODEL = "gpt-5.5"
_ENVELOPE = re.compile(r"\A<message [^>]*>(.*)</message>\Z", re.DOTALL)


def conversation(request: Request) -> list[str]:
    """What people, the model and tools said in a request, one line each."""
    lines = []
    for item in request.input:
        if item.get("role") == "developer":
            continue
        if item["type"] == "message":
            for part in item["content"]:
                value = part["text"].strip()
                if value.startswith("<system-notice"):
                    continue
                match = _ENVELOPE.match(value)
                lines.append(f"{item['role']}: {match[1] if match else value}")
        elif item["type"] == "function_call":
            lines.append(f"call {item['call_id']}: {item['name']} {item['arguments']}")
        elif item["type"] == "function_call_output":
            shown = json.dumps(item["output"])
            found = re.search(r"result call_\w+", shown)
            lines.append(f"tool {item['call_id']}: {found[0] if found else shown}")
        else:
            lines.append(f"assistant: [{item['type']}]")
    return lines


def _items(request: Request) -> list[dict[str, Any]]:
    """The input without the item IDs, which only a live session sends."""
    return [{k: v for k, v in item.items() if k != "id"} for item in request.input]


def continues(before: Request, after: Request) -> bool:
    """Whether a request extends an earlier one byte for byte.

    A reopened session has another ``prompt_cache_key``: Codex sets it to its thread.
    """
    return (
        before.body.get("instructions") == after.body.get("instructions")
        and before.body["tools"] == after.body["tools"]
        and _items(after)[: len(before.input)] == _items(before)
    )


class World:
    """A chat on the first controller, with every part it needs."""

    def __init__(self, stack: Stack, api: ScriptedResponses, factory: Any) -> None:  # noqa: F811
        self.stack = stack
        self.api = api
        self.factory = factory
        self.a = stack.controller("controller-a")
        self.b = stack.controller("controller-b")
        self.chat = Chat(factory, self.a.llm, model=MODEL)

    async def executor(self, executor_id: str = "exec-1") -> Executor:
        return await self.stack.executor(self.a, _ROOT, executor_id, harness=HarnessKind.CODEX)

    async def lose(self, executor: Executor) -> None:
        await executor.stop()
        await self.a.websocket.refresh_cluster_directory()


@pytest.fixture
async def world(
    factory: Any,  # noqa: F811
    tmp_path: Path,
    usage_capture: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *_: 0)
    async with ScriptedResponses() as api:
        stack = Stack(factory, tmp_path, usage_capture)
        await stack.provider("codex", model=MODEL, preset="codex_cli", api_base=api.url)
        yield World(stack, api, factory)
        await stack.close()
    assert _processes() == []


async def test_a_chat_with_tools(world: World, usage_events: list[Any]) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(
        reasoning("two at once"),
        text("Looking."),
        call("bash", {"command": "ls"}, "call_1"),
        call("bash", {"command": "pwd"}, "call_2"),
    )
    api.reply(text("Found it."))
    api.reply(text("Second answer."))
    answers = [(await chat.turn(question)).content for question in ("one", "two")]
    assert [answer.split("\n")[-1] for answer in answers] == ["Found it.", "Second answer."]
    expected = [
        "user: one",
        "assistant: [reasoning]",
        "assistant: Looking.",
        'call call_1: bash {"command": "ls"}',
        'call call_2: bash {"command": "pwd"}',
        "tool call_1: result call_1",
        "tool call_2: result call_2",
        "assistant: Found it.",
        "user: two",
    ]
    assert [conversation(request) for request in api.requests] == [
        expected[:1],
        expected[:7],
        expected,
    ]
    assert all(continues(a, b) for a, b in zip(api.requests, api.requests[1:], strict=False))
    assert len({request.body["prompt_cache_key"] for request in api.requests}) == 1
    assert executor.uploads() == 0
    booked = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert [event.usage.output_tokens.value for event in booked] == [10] * 3


async def test_the_executor_is_lost_with_an_open_call(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, chat = world.api, world.chat
    first = await world.executor()
    second = await world.executor("exec-2")
    execute = Router.execute

    async def lose(router: Router, *args: Any, **kwargs: Any) -> Any:
        await world.lose(first)
        return await execute(router, *args, **kwargs)

    monkeypatch.setattr(Router, "execute", lose)
    api.reply(reasoning("keep me"), call("bash", {"command": "ls"}, "call_1"))
    api.reply(text("Found it."))
    assert (await chat.turn("one")).content == "Found it."
    assert conversation(api.last) == [
        "user: one",
        "assistant: [reasoning]",
        'call call_1: bash {"command": "ls"}',
        "tool call_1: result call_1",
    ]
    assert continues(*api.requests)
    assert second.uploads() == 1


async def test_controllers_take_turns(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    for number, controller in enumerate((world.a, world.b, world.a)):
        chat.llm = controller.llm
        api.reply(text(f"Answer {number}."))
        await chat.turn(f"question {number}")
    assert conversation(api.last) == [
        "user: question 0",
        "assistant: Answer 0.",
        "user: question 1",
        "assistant: Answer 1.",
        "user: question 2",
    ]
    assert len(api.requests) == 3
    assert executor.uploads() == 0
    # Codex sets no cache lifetime; the field would only reopen its live thread.
    assert all("prompt_cache_ttl" not in exchange["config"] for exchange in executor.exchanges())


async def test_stop_and_go_on(world: World) -> None:
    api, chat = world.api, world.chat
    await world.executor()
    api.reply(text("First."))
    await chat.turn("one")
    cancel = asyncio.Event()
    api.reply(text("Never finished."), hold=asyncio.Event())
    turn = asyncio.create_task(chat.turn("two", cancel_event=cancel))
    await asyncio.wait_for(api.streaming.wait(), 30)
    cancel.set()
    await asyncio.wait({turn}, timeout=20)
    assert turn.done()
    api.reply(text("Third."))
    assert (await chat.turn("three")).content == "Third."
    lines = conversation(api.last)
    assert lines[:2] == ["user: one", "assistant: First."]
    assert [line for line in lines if line.startswith("user: ")][:3] == [
        "user: one",
        "user: two",
        "user: three",
    ]
    assert len(api.requests) == 3


async def test_a_fallback_and_the_return(world: World) -> None:
    api, chat = world.api, world.chat
    await world.executor()
    async with ScriptedAnthropic() as other:
        await add_ordinary_provider(world.stack, other)
        chat.model = await world.stack.route(("codex", MODEL), ("ordinary", BACKUP_MODEL))
        api.reply(reasoning("mine", "secret-of-one"), text("First."))
        await chat.turn("one")
        api.fail(503)
        other.reply(anthropic_text("From the other model."))
        assert (await chat.turn("two")).content == "From the other model."
        assert anthropic_conversation(other.last) == ["user: one", "assistant: First.", "user: two"]
        assert "secret-of-one" not in other.last.dump()

        world.a.llm.inference_recovery.availability = InferenceAvailability()
        for state in world.a.llm.inference_activity._states.values():
            state["last"] -= 3601
        api.reply(text("Back."))
        assert (await chat.turn("three")).content == "Back."
    assert conversation(api.last) == [
        "user: one",
        "assistant: [reasoning]",
        "assistant: First.",
        "user: two",
        "assistant: From the other model.",
        "user: three",
    ]
    assert continues(api.requests[0], api.last)
    assert len(api.requests) == 3


@pytest.mark.parametrize("limit", [150_000, None], ids=["limit", "model-window"])
async def test_codex_compacts_within_the_context_window_limit(
    world: World, limit: int | None
) -> None:
    api, chat = world.api, world.chat
    # Codex itself holds an unknown model to a smaller window than 1M.
    await world.stack.provider(
        "large",
        model="gpt-large",
        model_info={"context_window": 240_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model, chat.context_window_limit = "gpt-large", limit
    await world.executor()
    await chat.turn("one")
    # The adapter compacts at 90% of the window: 135,000 of the limit, 216,000 without.
    api.input_tokens = 140_000
    await chat.turn("two")
    api.input_tokens = 1_500
    api.reply(text("Third."))
    assert (await chat.turn("three")).content == "Third."
    assert len(chat.summaries()) == (1 if limit else 0)


@pytest.mark.parametrize("how", ["command", "idle"])
async def test_a_requested_compaction(world: World, how: str) -> None:
    api, chat = world.api, world.chat
    # The compaction request then offers the chat's own tools.
    chat.direct_chat = True
    await world.stack.provider(
        "small",
        model="gpt-small",
        model_info={"context_window": 100_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model = "gpt-small"
    executor = await world.executor()
    for number in range(1, 5):
        api.reply(text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")
    count = len(api.requests)
    await _compact(chat, how)
    assert len(api.requests) == count + 1
    assert chat.session.session_id != "session-hooks"
    (summary,) = chat.summaries()
    assert api.summary in summary["summary"]
    api.reply(text("Continued."))
    assert (await chat.turn("after")).content == "Continued."
    assert api.last.dump().count(api.summary) == 1
    assert conversation(api.last)[-1] == "user: after"
    delta = executor.exchanges()[-1]["delta"]
    assert [message["role"] for message in delta if message["role"] != "notice"] == ["user"]


@pytest.mark.parametrize("pending", ["result", "user"])
async def test_a_requested_compaction_after_a_stop_sends_nothing_twice(
    world: World, monkeypatch: pytest.MonkeyPatch, pending: str
) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "small",
        model="gpt-small",
        model_info={"context_window": 100_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model = "gpt-small"
    executor = await world.executor()
    for number in range(1, 4):
        api.reply(text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")
    cancel = asyncio.Event()
    if pending == "result":
        # The turn stops after the tool result is saved, before Codex gets it.
        execute = Router.execute

        async def stop_after(router: Router, *args: Any, **kwargs: Any) -> Any:
            result = await execute(router, *args, **kwargs)
            cancel.set()
            return result

        monkeypatch.setattr(Router, "execute", stop_after)
        api.reply(call("bash", {"command": "ls"}, "call_1"))
        with pytest.raises(StepInterrupted):
            await chat.turn("noted while stopped", cancel_event=cancel)
        monkeypatch.setattr(Router, "execute", execute)
    else:
        # The turn stops before Codex answers its user text.
        api.reply(text("Never finished."), hold=asyncio.Event())
        turn = asyncio.create_task(chat.turn("noted while stopped", cancel_event=cancel))
        await asyncio.wait_for(api.streaming.wait(), 30)
        cancel.set()
        await asyncio.wait({turn}, timeout=20)
        assert turn.done()
    requests = len(api.requests)

    await _compact(chat, "command")
    assert len(api.requests) == requests + 1
    (summary,) = chat.summaries()
    assert api.summary in summary["summary"]
    # The compaction took the pending input, so its anchor is new: neither the kept tail
    # nor the summary carries it.
    row = await world.stack.row(chat.session.session_id)
    assert row is not None and row.anchor is not None and row.anchor.startswith("compaction-")
    assert row.anchor not in {event["data"].get("harness_response_id") for event in chat.events()}

    api.reply(text("Continued."))
    assert (await chat.turn("after")).content == "Continued."
    assert api.last.dump().count(api.summary) == 1
    lines = conversation(api.last)
    assert lines[-1] == "user: after"
    assert sum(line.startswith("tool call_1") for line in lines) <= 1
    assert sum("noted while stopped" in line for line in lines) <= 1
    exchange = executor.exchanges()[-1]
    assert (exchange["anchor"], exchange["transcript"]) == (None, None)


async def test_a_compaction_is_booked_when_the_answer_fails(
    world: World, usage_events: list[Any]
) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "small",
        model="gpt-small",
        model_info={"context_window": 200_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model = "gpt-small"
    await world.executor()
    api.input_tokens = 181_000
    await chat.turn("one")
    api.input_tokens, api.cached_tokens = 1_500, 0
    api.fail(400, times=5)
    usage_events.clear()
    await chat.turn("two")

    # The summary of the compaction, before the answer failed.
    assert sum("CHECKPOINT" in request.dump() for request in api.requests) == 1
    booked = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert [
        (event.usage.input_tokens.value, event.usage.output_tokens.value) for event in booked
    ].count((1_500, 10)) == 1


@pytest.mark.parametrize("unread", [None, "usage", "usage and end"])
async def test_a_compaction_is_booked_once_when_the_turn_is_stopped(
    world: World, usage_events: list[Any], monkeypatch: pytest.MonkeyPatch, unread: str | None
) -> None:
    api, chat = world.api, world.chat
    withheld: list[str] = []
    receive = Executor.receive_json

    async def lose_in_transit(executor: Executor) -> dict[str, Any]:
        """Keep from the controller what it has not read when the person presses Stop."""
        while True:
            frame = await receive(executor)
            params = frame.get("params") or {}
            if unread and (params.get("harness_event") or {}).get("type") == "usage":
                withheld.append("usage")
            elif unread == "usage and end" and withheld and frame.get("method") == "llm.done":
                withheld.append("end")
            else:
                return frame

    monkeypatch.setattr(Executor, "receive_json", lose_in_transit)
    await world.stack.provider(
        "small",
        model="gpt-small",
        model_info={"context_window": 200_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model = "gpt-small"
    await world.executor()
    api.input_tokens = 181_000
    await chat.turn("one")
    api.input_tokens = 1_500

    def booked() -> int:
        """Count the compaction; the answer reads another number of input tokens."""
        return [
            (event.usage.input_tokens.value, event.usage.output_tokens.value)
            for event in usage_events
            if event.kind == "attempt_finalized"
        ].count((1_500, 10))

    # "usage and end": the executor is through with the exchange when Stop arrives.
    hold = None if unread == "usage and end" else asyncio.Event()
    api.reply(text("Too late."), hold=hold, input_tokens=1_700)
    usage_events.clear()
    cancel = asyncio.Event()
    turn = asyncio.create_task(chat.turn("two", cancel_event=cancel))
    async with asyncio.timeout(30):
        if hold is None:
            while "end" not in withheld:
                await asyncio.sleep(0.02)
        else:
            await api.streaming.wait()
            while not (withheld or booked()):
                await asyncio.sleep(0.02)
    assert booked() == (0 if unread else 1)
    cancel.set()
    await asyncio.wait({turn}, timeout=20)
    assert turn.done()

    assert sum("CHECKPOINT" in request.dump() for request in api.requests) == 1
    assert booked() == 1


async def test_a_compaction_books_its_cached_input_as_part_of_the_input(
    world: World, usage_events: list[Any]
) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "small",
        model="gpt-small",
        model_info={"context_window": 200_000},
        preset="codex_cli",
        api_base=api.url,
    )
    chat.model = "gpt-small"
    await world.executor()
    api.input_tokens = 181_000
    await chat.turn("one")
    # Every request from now on, the summary too, reads 1 000 of its 1 500 input tokens
    # from the cache.
    api.input_tokens, api.cached_tokens = 1_500, 1_000
    usage_events.clear()
    await chat.turn("two")

    assert sum("CHECKPOINT" in request.dump() for request in api.requests) == 1
    booked = {
        (event.usage.input_tokens.value, event.usage.cache_read_tokens.value)
        for event in usage_events
        if event.kind == "attempt_finalized"
    }
    assert booked == {(1_500, 1_000)}


class _SignIn:
    """The token endpoint of ChatGPT and the sign-in that Cognis keeps of it."""

    def __init__(self, world: World, name: str) -> None:
        self.world = world
        self.name = name
        self.account = "account-1"
        self.issued = 1

    def keep(self, account: str, *, expires_in: int) -> None:
        """Store what a completed sign-in stores."""
        self.account = account
        self.world.stack.secrets[self.name] = json.dumps(
            {
                "access_token": self._token(expires_in),
                "refresh_token": "synthetic-refresh",
                "account_id": account,
            }
        )

    def _token(self, expires_in: int) -> str:
        return _token(self.account, self.issued, expires_at=int(time.time()) + expires_in)

    async def refresh(self, _: web.Request) -> web.Response:
        self.issued += 1
        token = self._token(3_600)
        return web.json_response(
            {"access_token": token, "id_token": token, "refresh_token": "synthetic-refresh"}
        )


@pytest.fixture
async def sign_in(world: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_SignIn]:
    await world.stack.provider(
        "chatgpt",
        model="gpt-subscribed",
        preset="codex_cli",
        credential_kind="subscription_token",
        auth_config={"mode": "oauth", "provider": "chatgpt"},
        api_base=world.api.url,
    )
    async with world.factory() as db:
        name = _oauth_token_secret_name(await db.get(LLMProvider, "chatgpt"))
    world.chat.model = "gpt-subscribed"
    kept = _SignIn(world, name)
    app = web.Application()
    app.router.add_post("/token", kept.refresh)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setattr(chatgpt, "CHATGPT_OAUTH_TOKEN_URL", f"http://127.0.0.1:{port}/token")
    yield kept
    await runner.cleanup()


async def test_a_refreshed_sign_in_keeps_the_session(world: World, sign_in: _SignIn) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    sign_in.keep("account-1", expires_in=3_600)
    api.reply(reasoning("mine", "thinking-of-one"), text("First."))
    await chat.turn("one")
    row = await world.stack.row()
    # The token runs out between two turns, so Cognis gets another one for the next.
    sign_in.keep("account-1", expires_in=30)
    chat.llm = world.b.llm
    api.reply(text("Second."))
    await chat.turn("two")
    assert [request.credential for request in api.requests] == ["000001", "000002"]
    assert continues(*api.requests)
    assert conversation(api.last) == [
        "user: one",
        "assistant: [reasoning]",
        "assistant: First.",
        "user: two",
    ]
    assert executor.exchanges()[-1]["anchor"] == row.anchor
    assert (await world.stack.row()).native_session_id == row.native_session_id

    # Somebody signs in with another account; nothing of the first one may cross.
    sign_in.issued = 7
    sign_in.keep("account-2", expires_in=3_600)
    await chat.turn("three")
    assert api.last.credential == "000007"
    assert api.last.headers["chatgpt-account-id"] == "account-2"
    assert "thinking-of-one" not in api.last.dump()
    assert conversation(api.last) == [
        "user: one",
        "assistant: First.",
        "user: two",
        "assistant: Second.",
        "user: three",
    ]
    assert executor.exchanges()[-1]["anchor"] is None
    assert "account-2" not in str(vars(await world.stack.row()))


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
async def test_a_coding_loop_through_the_inference_api(world: World, stream: bool) -> None:
    """The counterpart of ``test_harness_api_sessions.py``'s loop on Claude Code."""
    api = world.api
    executor = await world.executor()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app(world)),
        base_url="http://cognis.test",
        headers={"x-test-user": OWNER, "x-test-key": "key-1"},
        timeout=120,
    ) as http:
        coder = Coder(Client(http, stream=stream), API_SYSTEM, model=f"codex/{MODEL}")
        api.reply(reasoning("plan"), text("Looking."), call("lookup", {"word": "a"}, "call_1"))
        await coder.ask({"role": "user", "content": "what is a"}, tools=[LOOKUP])
        api.reply(reasoning("more"), call("lookup", {"word": "b"}, "call_2"))
        await coder.ask(*coder.results(), tools=[LOOKUP])
        api.reply(text("Letters."))
        await coder.ask(*coder.results(), tools=[LOOKUP])
        api.reply(text("Sure."))
        answer = await coder.ask({"role": "user", "content": "thanks"}, tools=[LOOKUP])
    assert answer["message"]["content"] == "Sure."
    exchanges = executor.exchanges()
    assert [exchange["anchor"] is None for exchange in exchanges] == [True, False, False, False]
    assert [sent(exchange) for exchange in exchanges[1:]] == [
        ["tool: result call_1"],
        ["tool: result call_2"],
        ["user: thanks"],
    ]
    assert all(map(continues, api.requests, api.requests[1:]))
    assert conversation(api.last) == [
        "user: what is a",
        "assistant: [reasoning]",
        "assistant: Looking.",
        'call call_1: lookup {"word": "a"}',
        "tool call_1: result call_1",
        "assistant: [reasoning]",
        'call call_2: lookup {"word": "b"}',
        "tool call_2: result call_2",
        "assistant: Letters.",
        "user: thanks",
    ]
    assert len(await api_rows(world)) == 1
    assert executor.uploads() == 0
