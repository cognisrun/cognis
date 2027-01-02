"""Chats on Claude Code: the real agent loop, executor host and binary.

Only the model is scripted. Every test compares what the model received with the
conversation a reader of the chat would expect. Point ``COGNIS_TEST_CLAUDE_CODE_PATH`` at
an unpacked ``claude-agent-sdk`` wheel of the pinned version.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from cognis.core.agent_loop import AgentLoop, StepInterrupted
from cognis.core.forked_children import provision_forked_child
from cognis.core.tool_router import ToolRouter
from cognis.executor.config import get_config_paths
from cognis.executor.harness.install import CLAUDE_CODE_RELEASE
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.tool import Permission, ToolResult
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.availability import InferenceAvailability
from cognis.providers.llm.errors import LLMStreamProviderError
from cognis.providers.llm.harness.service import HarnessService
from cognis.store import queries
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.support.harness_stack import MODEL, Executor, Stack, collect
from tests.support.scripted_anthropic import (
    OVERFLOW,
    Request,
    ScriptedAnthropic,
    call,
    text,
    thinking,
)
from tests.unit.harness_env import until
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_forked_child_requests import _Fence
from tests.unit.test_harness_context_run_step import OWNER, Chat, Router, _compact

_INSTALLED = Path(
    os.environ.get("COGNIS_TEST_CLAUDE_CODE_PATH")
    or get_config_paths().data_dir / "harness" / "claude_code" / CLAUDE_CODE_RELEASE.version
)
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not (_INSTALLED / CLAUDE_CODE_RELEASE.binary).is_file(),
        reason="Claude Code is not installed; set COGNIS_TEST_CLAUDE_CODE_PATH",
    ),
]

BACKUP_MODEL = "claude-sonnet-5"
_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
_ENVELOPE = re.compile(r"\A<message [^>]*>(.*)</message>\Z", re.DOTALL)


def conversation(request: Request) -> list[str]:
    """What people, the model and tools said in a request, one line each.

    Controller notices and the harness's own additions are left out.
    """
    lines = []
    for message in request.messages:
        if message["role"] == "system":
            continue
        for block in message["content"]:
            if block["type"] == "text":
                value = block["text"].strip()
                if value.startswith(("<system-reminder>", "<system-notice", "[Image: source:")):
                    continue
                match = _ENVELOPE.match(value)
                lines.append(f"{message['role']}: {match[1] if match else value}")
            elif block["type"] == "tool_use":
                lines.append(f"call {block['id']}: {block['name']} {json.dumps(block['input'])}")
            elif block["type"] == "tool_result":
                shown = json.dumps(block["content"])
                found = re.search(r"result toolu_\w+", shown)
                lines.append(f"tool {block['tool_use_id']}: {found[0] if found else shown}")
            else:
                lines.append(f"{message['role']}: [{block['type']}]")
    return lines


def _plain(value: Any) -> Any:
    """A request part without its cache markers, which move with every request."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if key != "cache_control"}
    return [_plain(item) for item in value] if isinstance(value, list) else value


def continues(before: Request, after: Request) -> bool:
    """Whether the provider can read the whole earlier request from its prompt cache."""
    old, new = _plain(before.body), _plain(after.body)
    return (
        old["system"] == new["system"]
        and old["tools"] == new["tools"]
        and _plain(after.messages)[: len(before.messages)] == _plain(before.messages)
    )


async def add_ordinary_provider(stack: Stack, api: ScriptedAnthropic) -> None:
    """Store a provider whose requests Cognis builds itself."""
    stack.secrets["ordinary"] = "synthetic-key-ordinary"
    async with stack.factory() as db:
        await queries.create_llm_provider(
            db,
            provider_id="ordinary",
            display_name="ordinary",
            location="controller",
            backend="litellm",
            owner_email=SYSTEM_USER_EMAIL,
            config={
                "preset": "anthropic",
                "api_base": api.url,
                "auth_config": {"mode": "secret", "secret_name": "ordinary"},
                "models": [{"model_id": BACKUP_MODEL}],
            },
        )
        await db.commit()


class World:
    """A chat on the first controller, with every part it needs."""

    def __init__(self, stack: Stack, api: ScriptedAnthropic, factory: Any) -> None:  # noqa: F811
        self.stack = stack
        self.api = api
        self.factory = factory
        self.a = stack.controller("controller-a")
        self.b = stack.controller("controller-b")
        self.chat = Chat(factory, self.a.llm, model=MODEL)

    async def executor(self, executor_id: str = "exec-1") -> Executor:
        return await self.stack.executor(self.a, _INSTALLED, executor_id)

    async def lose(self, executor: Executor) -> None:
        await executor.stop()
        await self.a.websocket.refresh_cluster_directory()

    async def small_window(self) -> None:
        """Use a model whose window four long answers fill by half.

        A compaction keeps the newest 30 % as it is, so it needs more than that.
        """
        await self.stack.provider(
            "small",
            model="claude-small",
            model_info={"context_window": 100_000},
            api_base=self.api.url,
        )
        self.chat.model = "claude-small"

    def after_the_failback_time(self) -> None:
        """Let the next turn try the first target of the route again."""
        self.a.llm.inference_recovery.availability = InferenceAvailability()
        for state in self.a.llm.inference_activity._states.values():
            state["last"] -= 3601

    async def anchor(self) -> str:
        row = await self.stack.row()
        assert row is not None and row.anchor is not None
        return row.anchor


@pytest.fixture
async def world(
    factory: Any,  # noqa: F811
    tmp_path: Path,
    usage_capture: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *_: 0)
    async with ScriptedAnthropic() as api:
        stack = Stack(factory, tmp_path, usage_capture)
        await stack.provider(api_base=api.url)
        yield World(stack, api, factory)
        await stack.close()
    assert _processes() == 0


def _processes() -> int:
    return sum(
        any(CLAUDE_CODE_RELEASE.binary in part for part in child.cmdline())
        for child in psutil.Process().children(recursive=True)
        if child.status() != psutil.STATUS_ZOMBIE
    )


async def test_a_chat_with_tools(world: World, usage_events: list[Any]) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(
        thinking("two at once"),
        text("Looking."),
        call("Bash", {"command": "ls"}, "toolu_1"),
        call("Bash", {"command": "pwd"}, "toolu_2"),
    )
    api.reply(call("Bash", {"command": "id"}, "toolu_3"))
    api.reply(text("Found it."))
    api.reply(text("Second answer."))
    api.reply(call("Bash", {"command": "date"}, "toolu_4"))
    api.reply(text("Third answer."))

    answers = [(await chat.turn(question)).content for question in ("one", "two", "three")]

    assert [answer.split("\n")[-1] for answer in answers] == [
        "Found it.",
        "Second answer.",
        "Third answer.",
    ]
    expected = [
        "user: one",
        "assistant: [thinking]",
        "assistant: Looking.",
        'call toolu_1: Bash {"command": "ls"}',
        'call toolu_2: Bash {"command": "pwd"}',
        "tool toolu_1: result toolu_1",
        "tool toolu_2: result toolu_2",
        'call toolu_3: Bash {"command": "id"}',
        "tool toolu_3: result toolu_3",
        "assistant: Found it.",
        "user: two",
        "assistant: Second answer.",
        "user: three",
        'call toolu_4: Bash {"command": "date"}',
        "tool toolu_4: result toolu_4",
    ]
    assert [conversation(request) for request in api.requests] == [
        expected[:1],
        expected[:7],
        expected[:9],
        expected[:11],
        expected[:13],
        expected,
    ]
    assert all(continues(a, b) for a, b in zip(api.requests, api.requests[1:], strict=False))
    assert executor.uploads() == 0
    # Every response is booked once, by the executor that saw it.
    booked = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert [event.usage.output_tokens.value for event in booked] == [10] * 6
    assert {event.context.executor.executor_id for event in booked} == {"exec-1"}


class _Approving:
    async def evaluate(self, *_: Any, **__: Any) -> Any:
        return SimpleNamespace(
            decision="approve",
            reasoning=None,
            risk=None,
            path=None,
            latency_ms=0,
            call_id="eval-approved",
        )


class _ToolChat(Chat):
    """A chat whose tools really run, on the executor of its agent."""

    executor: Executor

    @property
    def agent(self) -> AgentDefinition:
        return super().agent.model_copy(
            update={"permissions": AgentPermissions(tool_permissions={"*": Permission.ALLOW})}
        )

    def loop(self) -> AgentLoop:
        loop = super().loop()
        loop.tool_router = ToolRouter(guardrails=_Approving(), non_bypassable_patterns=[])
        self.registry = ToolRegistry()
        for tool in self.executor.runner._configured_tool_definitions:
            self.registry.register(RegisteredTool(definition=tool))
        return loop


async def test_the_owners_private_tool_executor_hosts_its_session(world: World) -> None:
    api = world.api
    await world.stack.provider(
        "personal",
        model="claude-own",
        model_info={"context_window": 200_000},
        owner=OWNER,
        api_base=api.url,
    )
    # Sorted first, so only the agent's preference leads to the other one.
    idle = await world.executor("exec-0")
    executor = await world.stack.executor(
        world.a, _INSTALLED, "exec-1", enabled_tools=["bash"], owner_email=OWNER
    )
    chat = _ToolChat(world.factory, world.a.llm, model="claude-own")
    chat.executor = executor
    api.reply(call("Bash", {"command": "echo from-the-$((6 * 7))-tool"}, "toolu_1"))
    api.reply(text("Done."))

    connection = world.a.websocket.get_ready_connection("exec-1")
    answer = await chat.turn("one", executor_connection=connection, active_executor_id="exec-1")

    assert answer.content == "Done."
    assert [method for method, _ in executor.calls if method == "tool.execute"] == ["tool.execute"]
    assert len(executor.exchanges()) == 2
    assert idle.exchanges() == []
    assert "from-the-42-tool" in json.dumps(api.last.messages)

    # Shared now, the provider may not put its credential on a private executor.
    async with world.factory() as db:
        await queries.update_llm_provider(db, "personal", owner_email=SYSTEM_USER_EMAIL)
        await db.commit()
    api.reply(text("From the shared one."))
    executor.calls.clear()
    assert (await chat.turn("two")).content == "From the shared one."
    assert executor.exchanges() == []
    assert len(idle.exchanges()) == 1


async def test_pieces_that_meet_between_two_equal_characters(world: World) -> None:
    # The endpoint streams each block in two halves: "Co" + "ol." and, for the call,
    # '{"command": "printf \'a' + 'abbccddeeff\' | wc -c"}'.
    api = world.api
    executor = await world.stack.executor(world.a, _INSTALLED, "exec-1", enabled_tools=["bash"])
    chat = _ToolChat(world.factory, world.a.llm, model=MODEL)
    chat.executor = executor
    command = "printf 'aabbccddeeff' | wc -c"
    api.reply(text("Cool."), call("Bash", {"command": command}, "toolu_1"))
    api.reply(text("Done."))

    connection = world.a.websocket.get_ready_connection("exec-1")
    await chat.turn("count", executor_connection=connection, active_executor_id="exec-1")

    events = chat.events()
    assert [e["data"]["content"] for e in events if e["type"] == "assistant_message"] == [
        "Cool.",
        "Done.",
    ]
    [recorded] = [e["data"] for e in events if e["type"] == "tool_call"]
    assert json.loads(recorded["arguments"]) == {"command": command}
    # The command ran as the model wrote it.
    [result] = [
        block
        for message in api.last.messages
        for block in message["content"]
        if block["type"] == "tool_result"
    ]
    assert "\n12\n" in result["content"][0]["text"]


async def test_arguments_that_stream_longer_than_the_idle_limit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the start of the exchange may need the service's own heartbeat.
    monkeypatch.setattr("cognis.providers.llm.harness.service._LIVENESS_SECONDS", 0.2)
    api, chat = world.api, world.chat
    await world.stack.provider(
        "patient",
        model="claude-patient",
        model_info={"context_window": 200_000, "stream_idle_timeout_seconds": 2},
        api_base=api.url,
    )
    chat.model = "claude-patient"
    await world.executor()
    # Each piece comes within the limit, all of them take longer.
    api.reply(call("Bash", {"command": "ls"}, "toolu_1"), pause=1.2)
    api.reply(text("Done."))

    assert (await chat.turn("one")).content == "Done."
    assert conversation(api.last) == [
        "user: one",
        'call toolu_1: Bash {"command": "ls"}',
        "tool toolu_1: result toolu_1",
    ]


async def test_the_executor_is_lost_between_turns(world: World) -> None:
    api, chat = world.api, world.chat
    first = await world.executor()
    second = await world.executor("exec-2")
    api.reply(thinking("keep me"), text("First."))
    await chat.turn("one")
    assert len(first.exchanges()) == 1
    await world.lose(first)
    api.reply(text("Second."))
    await chat.turn("two")
    assert conversation(api.last) == [
        "user: one",
        "assistant: [thinking]",
        "assistant: First.",
        "user: two",
    ]
    assert continues(*api.requests)
    assert second.uploads() == 1


async def test_the_executor_is_lost_with_an_open_call(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, chat = world.api, world.chat
    first = await world.executor()
    await world.executor("exec-2")
    execute = Router.execute

    async def lose(router: Router, *args: Any, **kwargs: Any) -> Any:
        await world.lose(first)
        return await execute(router, *args, **kwargs)

    monkeypatch.setattr(Router, "execute", lose)
    api.reply(text("Looking."), call("Bash", {"command": "ls"}, "toolu_1"))
    api.reply(text("Found it."))
    assert (await chat.turn("one")).content.endswith("Found it.")
    assert conversation(api.last) == [
        "user: one",
        "assistant: Looking.",
        'call toolu_1: Bash {"command": "ls"}',
        "tool toolu_1: result toolu_1",
    ]
    assert len(api.requests) == 2


async def test_controllers_take_turns(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    for number, controller in enumerate((world.a, world.b, world.a, world.b)):
        chat.llm = controller.llm
        api.reply(text(f"Answer {number}."))
        await chat.turn(f"question {number}")
    assert conversation(api.last) == [
        "user: question 0",
        "assistant: Answer 0.",
        "user: question 1",
        "assistant: Answer 1.",
        "user: question 2",
        "assistant: Answer 2.",
        "user: question 3",
    ]
    assert len(api.requests) == 4
    assert executor.uploads() == 0


async def test_another_controller_takes_over_an_answer(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(text("First."))
    await chat.turn("one")
    history = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "First.", "harness_response_id": await world.anchor()},
        {"role": "user", "content": "two"},
    ]
    options = {
        "model": MODEL,
        "provider_id": "claude",
        "acting_user_email": OWNER,
        "cognis_session_id": "session-hooks",
        "cognis_harness_after_compaction": [],
    }
    api.reply(text("Lost answer."), hold=asyncio.Event())
    loser = asyncio.create_task(collect(world.a.llm.stream_generate(history, **options)))
    await asyncio.wait_for(api.streaming.wait(), 30)
    api.reply(text("Second."))

    winner = await collect(world.b.llm.stream_generate(history, **options))

    with pytest.raises(LLMStreamProviderError, match="took over"):
        await asyncio.wait_for(loser, 10)
    assert winner.text == "Second."
    assert conversation(api.last) == ["user: one", "assistant: First.", "user: two"]
    assert len(api.requests) == 3
    assert await world.anchor() == winner.response_id
    assert executor.host.status()["claude_code"]["live_sessions"] == 1


async def test_stop_and_go_on(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(text("First."))
    await chat.turn("one")
    cancel = asyncio.Event()
    api.reply(text("Never finished."), hold=asyncio.Event())
    turn = asyncio.create_task(chat.turn("two", cancel_event=cancel))
    await asyncio.wait_for(api.streaming.wait(), 30)
    cancel.set()
    await asyncio.wait({turn}, timeout=20)
    assert turn.done()
    async with asyncio.timeout(10):
        while executor.host.status()["claude_code"]["live_sessions"]:
            await asyncio.sleep(0.05)

    api.reply(text("Third."))
    assert (await chat.turn("three")).content == "Third."
    lines = conversation(api.last)
    assert lines[:2] == ["user: one", "assistant: First."]
    assert [line for line in lines if line.startswith("user: ")] == [
        "user: one",
        "user: two",
        "user: three",
    ]
    assert not any("No response requested" in line for line in lines)
    assert len(api.requests) == 3


async def test_a_fallback_serves_and_the_harness_continues_its_prefix(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    async with ScriptedAnthropic() as other:
        await add_ordinary_provider(world.stack, other)
        chat.model = await world.stack.route(("claude", MODEL), ("ordinary", BACKUP_MODEL))
        api.reply(thinking("mine"), text("First."), call("Bash", {"command": "ls"}, "toolu_1"))
        api.reply(text("Done."))
        await chat.turn("one")
        api.fail(529)
        other.reply(text("From the other model."))
        assert (await chat.turn("two")).content == "From the other model."
        assert conversation(other.last) == [
            "user: one",
            "assistant: First.",
            'call toolu_1: bash {"command": "ls"}',
            "tool toolu_1: result toolu_1",
            "assistant: Done.",
            "user: two",
        ]
        assert len(other.requests) == 1

        world.after_the_failback_time()
        api.reply(text("Back."))
        assert (await chat.turn("three")).content == "Back."
    assert conversation(api.last) == [
        "user: one",
        "assistant: [thinking]",
        "assistant: First.",
        'call toolu_1: Bash {"command": "ls"}',
        "tool toolu_1: result toolu_1",
        "assistant: Done.",
        "user: two",
        "assistant: From the other model.",
        "user: three",
    ]
    assert continues(api.requests[1], api.last)
    # First answer, tool result, the failed request, the return.
    assert len(api.requests) == 4
    assert executor.exchanges()[-1]["anchor"] is not None


async def test_a_fallback_to_another_claude_account(world: World) -> None:
    api, chat = world.api, world.chat
    await world.executor()
    await world.stack.provider("claude-2", secret="synthetic-key-000002", api_base=api.url)
    chat.model = await world.stack.route(("claude", MODEL), ("claude-2", MODEL))
    api.reply(thinking("private one", "signature-one"), text("First."))
    await chat.turn("one")
    api.fail(529)
    api.reply(thinking("private two", "signature-two"), text("Second."))
    assert (await chat.turn("two")).content == "Second."
    second = api.last
    assert conversation(second) == ["user: one", "assistant: First.", "user: two"]
    assert "private one" not in second.dump() and "signature-one" not in second.dump()

    world.after_the_failback_time()
    api.reply(text("Third."))
    await chat.turn("three")
    assert conversation(api.last) == [
        "user: one",
        "assistant: First.",
        "user: two",
        "assistant: Second.",
        "user: three",
    ]
    assert "private" not in api.last.dump() and "signature-" not in api.last.dump()
    assert [request.credential for request in api.requests] == [
        "api_key:000001",
        "api_key:000001",
        "api_key:000002",
        "api_key:000001",
    ]


async def test_a_replaced_credential(world: World) -> None:
    api, chat = world.api, world.chat
    await world.executor()
    api.reply(thinking("private", "signature-one"), text("First."))
    await chat.turn("one")
    world.stack.secrets["claude"] = "synthetic-key-000009"
    await chat.turn("two")
    assert api.last.credential == "api_key:000009"
    assert conversation(api.last) == ["user: one", "assistant: First.", "user: two"]
    assert "private" not in api.last.dump()


@pytest.mark.parametrize("move", ["live", "upload"])
async def test_changed_tools_never_meet_earlier_thinking(world: World, move: str) -> None:
    """Thinking is bound to the tools it was produced with; the API rejects it after a change."""
    api, chat = world.api, world.chat
    first = await world.executor()
    if move == "upload":
        await world.executor("exec-2")
    api.reply(thinking("bound to one tool"), text("First."))
    await chat.turn("one")
    if move == "upload":
        await world.lose(first)
    chat.extra_tools.append("lookup")
    api.reply(text("Second."))

    assert (await chat.turn("two")).content == "Second."
    second = api.last
    assert "lookup" in [tool["name"] for tool in second.body["tools"]]
    assert conversation(second) == ["user: one", "assistant: First.", "user: two"]
    assert len(api.requests) == 2

    # The new session goes on with its own thinking.
    api.reply(thinking("bound to two tools"), text("Third."))
    await chat.turn("three")
    api.reply(text("Fourth."))
    assert (await chat.turn("four")).content == "Fourth."
    assert continues(api.requests[-2], api.last)
    assert "assistant: [thinking]" in conversation(api.last)


async def test_a_failed_tool_reaches_the_model_as_failed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, chat = world.api, world.chat
    await world.executor()

    async def failed(_router: Router, tool_call: Any, *_: Any, **__: Any) -> ToolResult:
        return ToolResult(output=f"result {tool_call.call_id} failed", is_error=True)

    monkeypatch.setattr(Router, "execute", failed)
    api.reply(call("Bash", {"command": "ls"}, "toolu_1"))
    api.reply(text("It failed."))
    await chat.turn("one")
    # A new account rebuilds the session from the recorded history.
    world.stack.secrets["claude"] = "synthetic-key-000009"
    await chat.turn("two")

    live, rebuilt = api.requests[1], api.last
    assert api.last.credential == "api_key:000009"
    for request in (live, rebuilt):
        (result,) = [
            block
            for message in request.messages
            for block in message["content"]
            if block["type"] == "tool_result"
        ]
        assert (result["tool_use_id"], result.get("is_error")) == ("toolu_1", True)


async def test_a_missing_transcript_part(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(text("First."), call("Bash", {"command": "ls"}, "toolu_1"))
    api.reply(text("Done."))
    await chat.turn("one")
    await executor.host._discard_all()
    for path in (world.stack.directory / "objects").rglob("*"):
        if path.is_file():
            path.unlink()
    api.reply(text("Second."))
    assert (await chat.turn("two")).content == "Second."
    assert conversation(api.last) == [
        "user: one",
        "assistant: First.",
        'call toolu_1: Bash {"command": "ls"}',
        "tool toolu_1: result toolu_1",
        "assistant: Done.",
        "user: two",
    ]
    assert len(api.requests) == 3


async def test_the_harness_compacts_on_its_own(world: World, usage_events: list[Any]) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "small", model="claude-small", model_info={"context_window": 200_000}, api_base=api.url
    )
    chat.model = "claude-small"
    executor = await world.executor()
    await chat.turn("one")
    api.input_tokens = 190_000
    await chat.turn("two")
    api.input_tokens = 1_500
    api.reply(text("Third."))
    usage_events.clear()
    assert (await chat.turn("three")).content == "Third."

    # The Cognis session rotated with the summary, and the harness session went along.
    assert chat.session.session_id != "session-hooks"
    (summary,) = chat.summaries()
    assert api.summary in summary["summary"]
    assert await world.stack.row() is None
    booked = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert [event.usage.output_tokens.value for event in booked] == [10, 10]
    assert api.summary in api.last.dump()

    api.reply(text("Fourth."))
    await chat.turn("four")
    lines = conversation(api.last)
    assert lines[-3:] == ["user: three", "assistant: Third.", "user: four"]
    assert api.last.dump().count(api.summary) == 1
    assert "user: one" not in lines
    assert executor.uploads() == 0


async def test_a_compaction_is_booked_when_the_answer_fails(
    world: World, usage_events: list[Any]
) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "small", model="claude-small", model_info={"context_window": 200_000}, api_base=api.url
    )
    chat.model = "claude-small"
    await world.executor()
    await chat.turn("one")
    api.input_tokens = 190_000
    await chat.turn("two")
    api.input_tokens = 1_500
    api.fail(400, times=5)
    usage_events.clear()
    await chat.turn("three")

    # The summary of the compaction, before the answer failed.
    booked = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert [
        (event.usage.input_tokens.value, event.usage.output_tokens.value) for event in booked
    ].count((1_500, 10)) == 1


@pytest.mark.parametrize("limit", [300_000, None], ids=["limit", "model-window"])
async def test_the_harness_compacts_within_the_context_window_limit(
    world: World, limit: int | None
) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "large", model="claude-large", model_info={"context_window": 1_000_000}, api_base=api.url
    )
    chat.model, chat.context_window_limit = "claude-large", limit
    await world.executor()
    await chat.turn("one")
    # Claude Code compacts at its window less 20,000 for output and 13,000 to spare:
    # 267,000 of a 300,000 limit, 967,000 of the model's own window.
    api.input_tokens = 280_000
    await chat.turn("two")
    api.input_tokens = 1_500
    api.reply(text("Third."))
    assert (await chat.turn("three")).content == "Third."
    assert len(chat.summaries()) == (1 if limit else 0)


async def test_a_requested_compaction_keeps_the_context_window_limit(world: World) -> None:
    api, chat = world.api, world.chat
    await world.stack.provider(
        "large", model="claude-large", model_info={"context_window": 1_000_000}, api_base=api.url
    )
    # Four long answers fill the limit by half; a compaction keeps the newest 30 %.
    chat.model, chat.context_window_limit = "claude-large", 100_000
    executor = await world.executor()
    for number in range(1, 5):
        api.reply(text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")

    await _compact(chat, "command")

    exchanges = executor.exchanges()
    assert exchanges[-1]["compact"]
    # Another window would make the executor reopen the live session.
    assert {exchange["config"]["context_window"] for exchange in exchanges} == {100_000}


@pytest.mark.parametrize("how", ["command", "idle"])
@pytest.mark.parametrize("live", [True, False], ids=["live", "resumed"])
async def test_a_requested_compaction(world: World, how: str, live: bool) -> None:
    api, chat = world.api, world.chat
    # The compaction request then offers the chat's own tools.
    chat.direct_chat = True
    await world.small_window()
    executor = await world.executor()
    for number in range(1, 5):
        # Thinking makes the endpoint check what the compaction request is bound to.
        api.reply(thinking(f"plan {number}"), text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")
    count = len(api.requests)

    await _compact(chat, how)

    assert len(api.requests) == count + 1
    assert chat.session.session_id != "session-hooks"
    (summary,) = chat.summaries()
    assert api.summary in summary["summary"]
    if not live:
        await executor.host._discard_all()
    api.reply(thinking("after the summary"), text("Continued."))
    assert (await chat.turn("after")).content == "Continued."
    assert api.last.dump().count(api.summary) == 1
    lines = conversation(api.last)
    assert lines[-1] == "user: after"
    assert not any("question 1" in line or "Answer 1." in line for line in lines)
    # The compacted session goes on; nothing of the history is sent again.
    delta = executor.exchanges()[-1]["delta"]
    assert [message["role"] for message in delta if message["role"] != "notice"] == ["user"]


@pytest.mark.parametrize("pending", ["result", "user"])
async def test_a_requested_compaction_after_a_stop_sends_nothing_twice(
    world: World, monkeypatch: pytest.MonkeyPatch, pending: str
) -> None:
    api, chat = world.api, world.chat
    await world.small_window()
    executor = await world.executor()
    for number in range(1, 4):
        api.reply(text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")
    cancel = asyncio.Event()
    if pending == "result":
        # The turn stops after the tool result is saved, before Claude Code gets it.
        execute = Router.execute

        async def stop_after(router: Router, *args: Any, **kwargs: Any) -> Any:
            result = await execute(router, *args, **kwargs)
            cancel.set()
            return result

        monkeypatch.setattr(Router, "execute", stop_after)
        api.reply(call("Bash", {"command": "ls"}, "toolu_1"))
        with pytest.raises(StepInterrupted):
            await chat.turn("noted while stopped", cancel_event=cancel)
        monkeypatch.setattr(Router, "execute", execute)
    else:
        # The turn stops before Claude Code answers its user text.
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
    assert sum(line.startswith("tool toolu_1") for line in lines) <= 1
    assert sum("noted while stopped" in line for line in lines) <= 1
    exchange = executor.exchanges()[-1]
    assert (exchange["anchor"], exchange["transcript"]) == (None, None)


@pytest.mark.parametrize("compaction_overflows", [0, 10], ids=["compacts", "cannot-compact"])
async def test_an_overflow_does_not_repeat(world: World, compaction_overflows: int) -> None:
    api, chat = world.api, world.chat
    await world.small_window()
    executor = await world.executor()
    for number in range(1, 5):
        api.reply(text(f"Answer {number}." + " word" * 12_000))
        await chat.turn(f"question {number}")
    api.fail(400, message=OVERFLOW)
    api.compaction_overflows = compaction_overflows
    api.reply(text("Fits again."))
    count, exchanges = len(api.requests), len(executor.exchanges())

    assert (await chat.turn("question 5")).content == "Fits again."

    too_long, *compactions, last = api.requests[count:]
    assert len(last.dump()) < len(too_long.dump())
    lines = conversation(last)
    assert lines[-1] == "user: question 5"
    assert sum("Answer 4." in line for line in lines) == 1
    assert not any("Answer 1." in line for line in lines[1:])
    assert (api.summary in last.dump()) is (compaction_overflows == 0)
    if not compaction_overflows:
        # Claude Code itself shortened the conversation and asked again.
        assert len(compactions) == 1
    else:
        # Claude Code compacted once and failed; Cognis compacts from its own history
        # instead of asking the harness again. That one compaction is several requests:
        # Claude Code drops the oldest messages and tries again until it gives up.
        assert len(compactions) == 4
        assert not any(exchange.get("compact") for exchange in executor.exchanges()[exchanges:])
    (summary,) = chat.summaries()
    assert summary["summary"]

    api.reply(text("Goes on."))
    await chat.turn("question 6")
    assert conversation(api.last) == [*lines, "assistant: Fits again.", "user: question 6"]


@pytest.mark.parametrize("direct_chat", [True, False], ids=["chat", "step"])
async def test_a_fork_leaves_its_source_alone(world: World, direct_chat: bool) -> None:
    api, chat = world.api, world.chat
    chat.direct_chat = direct_chat
    await world.executor()
    api.reply(thinking("shared"), text("First."))
    await chat.turn("one")
    loop = chat.loop()
    child = await provision_forked_child(
        session_manager=loop.session_manager,
        providers=loop.providers,
        session_cache=loop.session_cache,
        source_session=chat.session,
        conversation=chat.conversation,
        agent=chat.agent,
        session_id="sess_fork_child",
        mode="hook",
        task_description="Side question",
        intention="Answer a side question.",
        delegation_metadata={"internal": True},
        through_seq=None,
    )
    before = api.last
    # The source goes on while the child answers.
    hold = asyncio.Event()
    api.reply(text("Second."), hold=hold)
    source = asyncio.create_task(chat.turn("two"))
    await asyncio.wait_for(api.streaming.wait(), 30)
    api.reply(text("Child."))
    await loop.run_internal_child_session(
        child_session=child,
        conversation=chat.conversation,
        agent=chat.agent,
        prompt="Side question.",
        parent_session=chat.session,
        cancel_event=asyncio.Event(),
        execution_fence=_Fence(),
    )
    asked = api.last
    hold.set()
    await source
    lines = conversation(asked)
    if direct_chat:
        # A fork of a chat offers the chat's tools and goes on from its transcript.
        assert lines[:3] == ["user: one", "assistant: [thinking]", "assistant: First."]
        assert _plain(asked.messages)[: len(before.messages)] == _plain(before.messages)
    else:
        # A step's fork plans its tools as a chat would; the source's thinking cannot
        # go along, so it starts from the Cognis history.
        assert lines[:2] == ["user: one", "assistant: First."]
    assert any("Side question." in line for line in lines[2:])
    assert not any("two" in line for line in lines)

    api.reply(text("Third."))
    await chat.turn("three")
    assert conversation(api.last) == [
        "user: one",
        "assistant: [thinking]",
        "assistant: First.",
        "user: two",
        "assistant: Second.",
        "user: three",
    ]
    parent, forked = await world.stack.row(), await world.stack.row("sess_fork_child")
    assert parent is not None and forked is not None
    assert parent.native_session_id != forked.native_session_id


async def test_a_finished_child_leaves_no_process_and_resumes_later(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    api.reply(text("First."))
    await chat.turn("one")
    loop = chat.loop()
    child = await provision_forked_child(
        session_manager=loop.session_manager,
        providers=loop.providers,
        session_cache=loop.session_cache,
        source_session=chat.session,
        conversation=chat.conversation,
        agent=chat.agent,
        session_id="sess_done_child",
        mode="hook",
        task_description="Side question",
        intention="Answer a side question.",
        delegation_metadata={"internal": True},
        through_seq=None,
    )

    async def ask(prompt: str) -> None:
        await loop.run_internal_child_session(
            child_session=child,
            conversation=chat.conversation,
            agent=chat.agent,
            prompt=prompt,
            parent_session=chat.session,
            cancel_event=asyncio.Event(),
            execution_fence=_Fence(),
        )

    # The executor ends the child's process only when the test lets it.
    released = asyncio.Event()
    close = HarnessService._close

    async def held_close(service: HarnessService, target: Any, record: Any) -> None:
        await released.wait()
        await close(service, target, record)

    monkeypatch.setattr(HarnessService, "_close", held_close)
    api.reply(text("Child."))
    # The answer does not wait for the process to end.
    await asyncio.wait_for(ask("Side question."), 30)
    assert _processes() == 2
    released.set()
    # Then only the chat's own session keeps its process.
    await until(lambda: _processes() == 1, timeout=30)

    api.reply(text("Again."))
    await ask("Follow-up question.")
    assert conversation(api.last) == [
        "user: one",
        "assistant: First.",
        "user: Side question.",
        "assistant: Child.",
        "user: Follow-up question.",
    ]
    # The follow-up went on from the child's stored transcript.
    assert executor.uploads() == 1
    await until(lambda: _processes() == 1, timeout=30)


def _cache_lifetimes(request: Request) -> set[str]:
    """The lifetimes of the request's cache markers; a marker without one lasts 5 minutes."""
    system = request.body.get("system")
    blocks = [
        *(system if isinstance(system, list) else []),
        *request.body.get("tools", []),
        *(
            block
            for message in request.messages
            if isinstance(message["content"], list)
            for block in message["content"]
        ),
    ]
    return {block["cache_control"].get("ttl", "5m") for block in blocks if "cache_control" in block}


@pytest.mark.parametrize("credential", ["api_key", "subscription_token"])
async def test_a_chat_caches_for_an_hour_and_its_child_for_five_minutes(
    world: World, credential: str
) -> None:
    # Left alone, Claude Code caches for 5 minutes with an API key and for an hour on a
    # subscription, children included.
    api, chat = world.api, world.chat
    await world.stack.provider(
        "claude-account",
        model="claude-account-model",
        model_info={"context_window": 200_000},
        api_base=api.url,
        credential_kind=credential,
        secret="synthetic-key-000002",
    )
    chat.model = "claude-account-model"
    await world.executor()
    api.reply(text("First."))
    await chat.turn("one")
    assert _cache_lifetimes(api.last) == {"1h"}

    loop = chat.loop()
    child = await provision_forked_child(
        session_manager=loop.session_manager,
        providers=loop.providers,
        session_cache=loop.session_cache,
        source_session=chat.session,
        conversation=chat.conversation,
        agent=chat.agent,
        session_id="sess_short_child",
        mode="hook",
        task_description="Side question",
        intention="Answer a side question.",
        delegation_metadata={"internal": True},
        through_seq=None,
    )
    api.reply(text("Child."))
    await loop.run_internal_child_session(
        child_session=child,
        conversation=chat.conversation,
        agent=chat.agent,
        prompt="Side question.",
        parent_session=chat.session,
        cancel_event=asyncio.Event(),
        execution_fence=_Fence(),
    )
    assert _cache_lifetimes(api.last) == {"5m"}

    # A one-shot request of the chat, such as its title, is never continued.
    api.reply(text("A title"))
    await world.a.llm.generate(
        [{"role": "system", "content": "Write a title."}, {"role": "user", "content": "one"}],
        model="claude-account-model",
        provider_id="claude-account",
        task_type="title",
        acting_user_email=OWNER,
        cognis_session_id=chat.session.session_id,
    )
    assert "Write a title." in api.last.system
    assert _cache_lifetimes(api.last) == {"5m"}


async def test_images_reach_the_model(world: World) -> None:
    api = world.api
    await world.executor()
    image = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_PNG}"}}
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": [{"type": "text", "text": "what is this"}, image]},
    ]
    options = {
        "model": MODEL,
        "provider_id": "claude",
        "acting_user_email": OWNER,
        "cognis_session_id": "session-hooks",
        "cognis_harness_after_compaction": [],
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}],
    }
    api.reply(call("Read", {"file_path": "a.png"}, "toolu_1"))
    answer = await collect(world.a.llm.stream_generate(messages, **options))
    messages += [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": '{"file_path": "a.png"}'},
                }
            ],
            "harness_response_id": answer.response_id,
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": [image]},
    ]
    await collect(world.a.llm.stream_generate(messages, **options))
    first, second = api.requests
    assert conversation(first) == ["user: what is this", "user: [image]"]
    (result,) = [
        block
        for message in second.messages
        for block in message["content"]
        if block["type"] == "tool_result"
    ]
    # Claude Code adds a line with the place of its own copy.
    assert result["content"][0]["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": _PNG,
    }


async def test_a_title_during_an_answer(world: World) -> None:
    api, chat = world.api, world.chat
    executor = await world.executor()
    hold = asyncio.Event()
    api.reply(text("First."), hold=hold)
    turn = asyncio.create_task(chat.turn("one"))
    await asyncio.wait_for(api.streaming.wait(), 30)
    api.reply(text("A title"))
    title = await world.a.llm.generate(
        [{"role": "system", "content": "Write a title."}, {"role": "user", "content": "one"}],
        model=MODEL,
        provider_id="claude",
        task_type="title",
        acting_user_email=OWNER,
        cognis_session_id="session-hooks",
    )
    assert title["choices"][0]["message"]["content"] == "A title"
    assert "Write a title." in api.last.system
    assert conversation(api.last) == ["user: one"]
    hold.set()
    assert (await turn).content == "First."
    await chat.turn("two")
    assert conversation(api.last) == ["user: one", "assistant: First.", "user: two"]
    assert continues(api.requests[0], api.last)
    assert executor.uploads() == 0
    assert len(api.requests) == 3
