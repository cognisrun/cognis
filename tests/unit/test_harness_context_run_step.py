"""A model whose harness owns the context, observed through ``AgentLoop.run_step``.

The turns run with the real context assembler, session cache, compaction strategy
and session manager over an in-memory event log and a SQLite store. The scripted
model follows the provider interface of ``docs/specs/17-harness-providers.md``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from cognis.core.agent_loop import (
    CHAT_POLICY,
    WORKFLOW_POLICY,
    AgentLoop,
    PauseWaiter,
    SessionLock,
    StepContext,
    direct_chat_inference_contract,
)
from cognis.core.commands import CommandDispatcher
from cognis.core.compaction import CompactionStrategy
from cognis.core.context import ContextAssembler
from cognis.core.forked_children import provision_forked_child
from cognis.core.session import SessionManager, SessionRotationConflictError
from cognis.core.session_cache import SessionCache
from cognis.models.agent import AgentDefinition, AgentLLMConfig
from cognis.models.config import ModelInfo
from cognis.models.session import ConversationContext, ConversationModel, SessionModel
from cognis.models.tool import NativeToolDefinition, ToolCall, ToolResult, ToolSource
from cognis.models.workflow import StepDefinition
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.errors import LLMStreamProviderError
from cognis.providers.llm.execution import PreparedInference
from cognis.providers.llm.litellm import LiteLLMProvider
from cognis.providers.llm.recovery_policy import NamedRouteConfig
from cognis.providers.llm.route_store import InferenceRouteStore
from cognis.providers.llm.service import LLMService
from cognis.providers.memory.backends import MemoryBackends
from cognis.store import queries
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_agent_loop import _NoopEventBus, _NoopRememberQueue
from tests.unit.test_context_assembler import _Memory
from tests.unit.test_context_assembler import _SessionManager as _AssemblerSessionManager
from tests.unit.test_context_projection_run_step import _ToolOutputStore
from tests.unit.test_forked_child_requests import _Fence, _IntarisStreams

OWNER = "owner@hooks.test"
WINDOW = 40_000
COGNIS_WINDOW = 100_000
EVIDENCE = " ".join(f"line {number}" for number in range(10_000))
PLACEHOLDER = "Tool output omitted from prompt."


@dataclass
class Reply:
    """One scripted response: text or tool calls, and what the harness reports."""

    text: str | None = None
    calls: tuple[str, ...] = ()
    response_id: str | None = None
    compactions: tuple[str, ...] = ()
    prompt_tokens: int = 0


class HarnessLLM:
    """A provider that keeps the session itself, below the ``LLMProvider`` interface."""

    context_owner = "harness"

    def __init__(self, *replies: Reply | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict[str, Any]]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.summary: str | Exception = "harness summary"
        self.summary_calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
        self.rebinds: list[tuple[str, str]] = []
        self.rebind_error: Exception | None = None
        self.on_request: Any = None

    async def get_model_info(self, model: str | None, **_: object) -> ModelInfo:
        return ModelInfo(
            model_id=model or "claude-test",
            context_window=WINDOW,
            max_input_tokens=WINDOW,
            max_output_tokens=1_024,
            context_owner=self.context_owner,
            supported_cache_ttls=["5m", "1h"],
        )

    async def resolve_model_target(self, **_: object) -> tuple[str, str]:
        return "claude-test", "harness"

    def count_tokens(self, text: Any, model: str | None = None) -> int:
        return len(str(text)) // 4

    def count_messages_tokens(
        self, messages: list[dict[str, Any]], model: str | None = None
    ) -> int:
        return sum(self.count_tokens(json.dumps(m, default=str)) for m in messages)

    async def stream_generate(self, messages: list[dict[str, Any]], **kwargs: Any):
        if kwargs.get("cognis_harness_compact"):
            self.summary_calls.append(([dict(message) for message in messages], kwargs))
            if isinstance(self.summary, Exception):
                raise self.summary
            yield {"choices": [{"delta": {"content": self.summary[:7]}}]}
            yield {
                "choices": [{"delta": {"content": self.summary[7:]}, "finish_reason": "stop"}],
                "harness": {"response_id": None, "compactions": []},
            }
            return
        self.requests.append([dict(message) for message in messages])
        self.kwargs.append(kwargs)
        if self.on_request is not None:
            self.on_request(len(self.requests))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        delta: dict[str, Any] = {}
        if reply.text is not None:
            delta["content"] = reply.text
        if reply.calls:
            delta["tool_calls"] = [
                {
                    "index": index,
                    "id": call_id,
                    "function": {"name": "bash", "arguments": json.dumps({"command": call_id})},
                }
                for index, call_id in enumerate(reply.calls)
            ]
        chunk: dict[str, Any] = {
            "choices": [{"delta": delta, "finish_reason": "tool_calls" if reply.calls else "stop"}]
        }
        if reply.prompt_tokens:
            chunk["usage"] = {"prompt_tokens": reply.prompt_tokens, "completion_tokens": 1}
        if reply.response_id is not None:
            chunk["harness"] = {
                "response_id": reply.response_id,
                "compactions": list(reply.compactions),
            }
        yield chunk

    async def rebind_harness_session(self, old_session_id: str, new_session_id: str) -> None:
        self.rebinds.append((old_session_id, new_session_id))
        if self.rebind_error is not None:
            raise self.rebind_error


class CognisLLM(HarnessLLM):
    """An ordinary provider, answering from the same script."""

    context_owner = "cognis"

    async def generate(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.summary_calls.append(([dict(message) for message in messages], kwargs))
        return {"choices": [{"message": {"content": self.summary}}]}


class Router:
    def __init__(self, output_size: int = 20) -> None:
        self.output_size = output_size

    async def execute(self, tool_call: ToolCall, *_: object, **__: object) -> ToolResult:
        output = f"result {tool_call.call_id} " + EVIDENCE[: self.output_size]
        return ToolResult(
            output=output, metadata={"_raw_output": output, "original_size": len(output)}
        )


class Intaris(_IntarisStreams):
    """The shared event log; a new session starts empty."""

    async def update_session_status(self, *_: Any, **__: Any) -> None:
        return None

    async def get_session(self, session_id: str, **_: Any) -> Any:
        return SimpleNamespace(
            intention="Inspect the repository",
            title=None,
            status="active",
            updated_at=None,
            analytics_enabled=None,
            guardrails_enabled=None,
            policy={"evaluation_policy_version": "hybrid_v1", "profile": "balanced"},
        )


@dataclass
class Chat:
    """One conversation; every turn runs on a replica that knows only the log."""

    factory: Any
    llm: Any
    model: str = "claude-test"
    intaris: Intaris = field(default_factory=Intaris)
    output_size: int = 20
    session: SessionModel = field(
        default_factory=lambda: SessionModel(
            session_id="session-hooks",
            intaris_session_id="session-hooks",
            conversation_id="conv-hooks",
            user_email=OWNER,
            agent_id="agent-hooks",
        )
    )
    rotate: Any = None
    cache: Any = None
    # Executor tools beside ``bash``, from the next turn on.
    extra_tools: list[str] = field(default_factory=list)
    # Turns run under the direct-chat contract, as in a Cognis chat: its forks and
    # compactions offer exactly its tools.
    direct_chat: bool = False
    # The agent's context window limit.
    context_window_limit: int | None = None

    @property
    def agent(self) -> AgentDefinition:
        return AgentDefinition(
            agent_id="agent-hooks",
            owner_email=OWNER,
            name="Hooks",
            llm_config=AgentLLMConfig(
                model=self.model, context_window_limit=self.context_window_limit
            ),
        )

    @property
    def conversation(self) -> ConversationModel:
        return ConversationModel(
            conversation_id="conv-hooks",
            user_email=OWNER,
            agent_id="agent-hooks",
            active_session_id=self.session.session_id,
            context=ConversationContext(type="web"),
        )

    def loop(self) -> AgentLoop:
        """Start a replica: empty caches over the shared log and database."""
        cache = SessionCache(self.intaris)
        self.cache = cache
        providers = SimpleNamespace(
            llm=self.llm, guardrails=self.intaris, memory=MemoryBackends({"mnemory": _Memory()})
        )
        manager = SessionManager(self.factory, providers, cache)
        if self.rotate is not None:
            manager.rotate_session = self.rotate(manager.rotate_session)
        registry = ToolRegistry()
        for name in ["bash", *self.extra_tools]:
            registry.register(
                RegisteredTool(
                    definition=NativeToolDefinition(
                        name=name,
                        description=name,
                        parameters={"type": "object", "properties": {}},
                        source=ToolSource(type="executor"),
                        read_only=False,
                    )
                )
            )
        self.registry = registry
        runtime = SimpleNamespace(
            tool_registry=registry,
            rebuild_tool_registry=None,
            program_policy=None,
            executor_connection=None,
            executor_environment=None,
            executor_pool=None,
            refresh_executor_pool=None,
            active_executor_id=None,
            runtime_info={},
            cleanup=AsyncMock(),
        )

        async def runtime_factory(*_: Any, **__: Any) -> Any:
            return runtime

        self.runtime_factory = runtime_factory
        return AgentLoop(
            providers=providers,
            session_manager=manager,
            session_cache=cache,
            context_assembler=ContextAssembler(
                memory=MemoryBackends({"mnemory": _Memory()}),
                guardrails=self.intaris,
                llm=self.llm,
                session_cache=cache,
                session_manager=_AssemblerSessionManager(),
            ),
            compaction_strategy=CompactionStrategy(
                guardrails=self.intaris,
                llm=self.llm,
                session_cache=cache,
                preserve_turns=1,
                llm_max_attempts=1,
                session_factory=self.factory,
            ),
            tool_router=Router(self.output_size),
            remember_queue=_NoopRememberQueue(),
            event_bus=_NoopEventBus(),
            session_lock=SessionLock(),
            pause_waiter=PauseWaiter(),
            tool_output_store=_ToolOutputStore(),
            session_factory=self.factory,
            step_runtime_factory=runtime_factory,
        )

    async def turn(self, text: str, *, policy: Any = CHAT_POLICY, **kwargs: Any) -> Any:
        loop = self.loop()
        if self.direct_chat:
            step, surface = direct_chat_inference_contract({}, text)
            kwargs = {
                "controller_tool_surface": surface,
                "interaction_mode": "step_requests",
                **kwargs,
            }
        else:
            step = StepDefinition(name="direct", type="run", prompt="")
        ctx = StepContext(
            step_definition=step,
            session=self.session,
            conversation=self.conversation,
            agent=self.agent,
            executor_agent=self.agent,
            policy=policy,
            user_message=text,
            turn_id=f"turn-{text}",
            tool_registry=self.registry,
            **kwargs,
        )
        self.ctx = ctx
        try:
            output = await loop.run_step(ctx)
            self.usage = self.cache.get_context_usage(self.session.session_id)
            return output
        finally:
            await self.follow()

    async def follow(self) -> None:
        """Continue in the session the conversation now points to."""
        async with self.factory() as db:
            row = await queries.get_conversation(db, "conv-hooks")
            active = row.active_session_id
        if active != self.session.session_id:
            self.session = self.session.model_copy(
                update={"session_id": active, "intaris_session_id": active}
            )

    def events(self, session_id: str | None = None) -> list[dict[str, Any]]:
        return self.intaris.streams[session_id or self.session.session_id]

    def tail(self) -> list[str]:
        """What the rotated session kept verbatim."""
        return [
            str(event["data"].get("content") or event["data"].get("call_id"))
            + (" result" if event["type"] == "tool_result" else "")
            for event in self.events()
            if event["type"] in {"user_message", "assistant_message", "tool_call", "tool_result"}
        ]

    def summaries(self) -> list[dict[str, Any]]:
        return [event["data"] for event in self.events() if event["type"] == "compaction_summary"]


def _anchors(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Where the response IDs are: the message's role and its ID."""
    return [
        (message["role"], message["harness_response_id"])
        for message in messages
        if "harness_response_id" in message
    ]


def _delta(messages: list[dict[str, Any]], anchor: str) -> list[str]:
    """What the service sends for a session that ended with ``anchor``."""
    last = max(
        index
        for index, message in enumerate(messages)
        if message.get("harness_response_id") == anchor
    )
    return [str(message.get("content")) for message in messages[last + 1 :]]


def _harness_keys(kwargs: dict[str, Any]) -> set[str]:
    return {key for key in kwargs if key.startswith("cognis_harness")}


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["harness", "cognis"])
async def test_only_a_harness_gets_a_transcript_far_above_its_window(factory, owner: str) -> None:  # noqa: F811
    replies = [
        *(
            Reply(calls=(f"call_{i}",), response_id=f"r{i}", prompt_tokens=900)
            for i in range(1, 25)
        ),
        Reply("Done.", response_id="r25", prompt_tokens=1_234),
    ]
    llm = HarnessLLM(*replies) if owner == "harness" else CognisLLM(*replies)
    chat = Chat(factory, llm, output_size=30_000)

    output = await chat.turn("one")

    projected = any(PLACEHOLDER in str(message) for message in llm.requests[-1])
    decisions = [
        event for event in chat.events() if event["data"].get("event") == "context_projection"
    ]
    if owner == "harness":
        assert output.content == "Done."
        assert llm.count_messages_tokens(llm.requests[-1]) > WINDOW
        assert not projected and decisions == []
        assert llm.summary_calls == []
        assert chat.session.session_id == "session-hooks"
        # The display follows what the harness reported, not the transcript estimate.
        assert chat.usage["prompt_tokens"] == 1_234
        for kwargs in llm.kwargs:
            assert not kwargs.get("cache_breakpoint_index")
            assert not kwargs.get("cognis_prompt_cache_keepalive")
            assert _harness_keys(kwargs) == {
                "cognis_harness_after_compaction",
                "cognis_harness_cache_ttl",
            }
    else:
        assert projected or llm.summary_calls
        assert all(_anchors(request) == [] for request in llm.requests)
        assert all(_harness_keys(kwargs) == set() for kwargs in llm.kwargs)
        assert not any("harness_response_id" in event["data"] for event in chat.events())

    # The next turn starts cold on the same history and follows the same rule.
    llm.replies = [Reply("Again.", response_id="r26")]
    await chat.turn("two")
    if owner == "harness":
        assert not any(PLACEHOLDER in str(message) for message in llm.requests[-1])
        assert not any(
            event["data"].get("event") == "context_projection" for event in chat.events()
        )


@pytest.mark.asyncio
async def test_response_ids_survive_a_restart_and_leave_only_new_input(factory) -> None:  # noqa: F811
    """Text, tool-only and parallel responses replay like the live request had them."""
    llm = HarnessLLM(
        Reply(calls=("a", "b"), response_id="tools-only"),
        Reply("Checking.", calls=("c",), response_id="text-and-tool"),
        Reply("Done.", response_id="final"),
        Reply("Second.", response_id="next"),
    )
    chat = Chat(factory, llm)

    await chat.turn("one")
    await chat.turn("two")

    assert _anchors(llm.requests[1]) == [("assistant", "tools-only")]
    assert [text[:8] for text in _delta(llm.requests[1], "tools-only")[:2]] == [
        "result a",
        "result b",
    ]
    assert _delta(llm.requests[2], "text-and-tool")[0].startswith("result c")
    # A replica that knows only the event log finds the same anchors.
    assert _anchors(llm.requests[3]) == [
        ("assistant", "tools-only"),
        ("assistant", "text-and-tool"),
        ("assistant", "final"),
    ]
    first = next(m for m in llm.requests[3] if m.get("harness_response_id") == "tools-only")
    assert [call["id"] for call in first["tool_calls"]] == ["a", "b"]
    assert any("two" in text for text in _delta(llm.requests[3], "final"))
    assert not any("Done." in text for text in _delta(llm.requests[3], "final"))
    recorded = {
        (event["type"], event["data"].get("call_id")): event["data"]["harness_response_id"]
        for event in chat.events()
        if "harness_response_id" in event["data"] and event["type"] != "assistant_message"
    }
    assert recorded == {
        ("tool_call", "a"): "tools-only",
        ("tool_call", "b"): "tools-only",
        ("tool_call", "c"): "text-and-tool",
    }

    # Another provider continues the conversation without any trace of the harness.
    chat.llm = CognisLLM(Reply("Third."))
    await chat.turn("three")
    assert "harness_response_id" not in json.dumps(chat.llm.requests, default=str)
    assert _harness_keys(chat.llm.kwargs[0]) == set()


@pytest.mark.asyncio
async def test_a_compaction_at_the_first_exchange_keeps_only_that_turn(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2", compactions=("native summary",)),
        Reply("Third.", response_id="r3"),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")

    output = await chat.turn("two")

    assert output.content == "Second."
    new = chat.session.session_id
    assert new != "session-hooks"
    assert llm.rebinds == [("session-hooks", new)]
    # A continuation of this turn, as a child runs it, uses the live session.
    assert chat.ctx.session.session_id == new
    assert len(chat.tail()) == 2 and "two" in chat.tail()[0] and chat.tail()[1] == "Second."
    (summary,) = chat.summaries()
    assert summary["summary"].startswith("native summary")
    assert summary["trigger"] == "harness_compaction"
    assert "harness_response_id" not in summary
    assert llm.summary_calls == []

    await chat.turn("three")
    assert chat.session.session_id == new
    assert _anchors(llm.requests[-1]) == [("assistant", "r2")]
    # The summary is history: the harness's system prompt stays what it was.
    prompt, history = llm.requests[-1][:2]
    assert prompt == llm.requests[0][0]
    assert history["role"] == "system" and "native summary" in history["content"]
    assert not any("First." in str(message) for message in llm.requests[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [CHAT_POLICY, WORKFLOW_POLICY], ids=["chat", "workflow"])
async def test_a_compaction_amid_tool_work_keeps_the_results_it_never_saw(
    factory,  # noqa: F811
    policy: Any,
) -> None:
    llm = HarnessLLM(
        Reply(calls=("a",), response_id="r1"),
        Reply(calls=("b", "c"), response_id="r2"),
        Reply(calls=("d",), response_id="r3", compactions=("mid-turn summary",)),
        Reply("Done.", response_id="r4"),
        *(Reply("Done.", response_id=f"extra{i}") for i in range(4)),
    )
    chat = Chat(factory, llm)

    await chat.turn("one", policy=policy)

    assert chat.session.session_id != "session-hooks"
    kept = chat.tail()
    # The results of b and c were the exchange's input.
    # A workflow step records no user message: its prompt is rendered every time.
    if policy is CHAT_POLICY:
        assert "one" in kept.pop(0)
    assert kept[:7] == ["b", "b result", "c", "c result", "d", "d result", "Done."]
    assert len(chat.summaries()) == 1
    assert len(llm.rebinds) == 1


@pytest.mark.asyncio
async def test_two_compactions_in_one_turn_rotate_once_with_the_last(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("Earlier.", response_id="r0"),
        Reply(calls=("a",), response_id="r1", compactions=("first", "second")),
        Reply(calls=("b",), response_id="r2"),
        Reply("Done.", response_id="r3", compactions=("third",)),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")

    await chat.turn("two")

    (summary,) = chat.summaries()
    assert summary["summary"].startswith("third")
    assert "two" in chat.tail()[0]
    assert chat.tail()[1:] == ["b", "b result", "Done."]
    assert len(llm.rebinds) == 1


@pytest.mark.asyncio
async def test_a_turn_that_fails_later_still_mirrors_its_compaction(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("Earlier.", response_id="r0"),
        Reply(calls=("a",), response_id="r1", compactions=("native summary",)),
        *(
            LLMStreamProviderError("denied", payload={"category": "authentication"})
            for _ in range(4)
        ),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")

    output = await chat.turn("two")

    assert output.error
    (summary,) = chat.summaries()
    assert summary["summary"].startswith("native summary")
    assert "two" in chat.tail()[0] and chat.tail()[1:3] == ["a", "a result"]
    assert len(llm.rebinds) == 1


@pytest.mark.asyncio
async def test_an_empty_response_keeps_its_anchor_for_the_reprompt(factory) -> None:  # noqa: F811
    llm = HarnessLLM(Reply("", response_id="empty"), Reply("Answer.", response_id="r2"))
    chat = Chat(factory, llm)

    output = await chat.turn("one")

    assert output.content == "Answer."
    (reminder,) = _delta(llm.requests[1], "empty")
    assert "previous response was empty" in reminder

    # A compaction right after an empty response is still mirrored.
    llm.replies = [
        Reply("", response_id="empty-2"),
        Reply("Later.", response_id="r3", compactions=("native summary",)),
    ]
    await chat.turn("two")
    (summary,) = chat.summaries()
    assert summary["summary"].startswith("native summary")
    assert "two" in chat.tail()[0] and chat.tail()[1:] == ["Later."]


def _refusing(_original: Any) -> Any:
    async def rotate_session(**_: Any) -> Any:
        raise SessionRotationConflictError("Conversation active session changed")

    return rotate_session


@pytest.mark.asyncio
async def test_a_refused_rotation_keeps_the_conversation_and_its_history(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2", compactions=("native summary",)),
        Reply("Third.", response_id="r3"),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")
    chat.rotate = _refusing

    output = await chat.turn("two")

    assert output.content == "Second."
    assert chat.session.session_id == "session-hooks"
    assert llm.rebinds == []
    assert chat.summaries() == []
    chat.rotate = None
    await chat.turn("three")
    assert _anchors(llm.requests[-1]) == [("assistant", "r1"), ("assistant", "r2")]


@pytest.mark.asyncio
async def test_a_failed_rebind_keeps_the_rotated_conversation_working(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2", compactions=("native summary",)),
        Reply("Third.", response_id="r3"),
    )
    llm.rebind_error = RuntimeError("row is held elsewhere")
    chat = Chat(factory, llm)
    await chat.turn("one")

    output = await chat.turn("two")
    after = await chat.turn("three")

    assert output.content == "Second." and after.content == "Third."
    assert len(llm.rebinds) == 1
    assert _anchors(llm.requests[-1]) == [("assistant", "r2")]


@pytest.mark.asyncio
async def test_a_cancelled_turn_finishes_a_started_rotation(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2", compactions=("native summary",)),
        Reply("Third.", response_id="r3"),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")
    started = asyncio.Event()
    release = asyncio.Event()

    def pausing(original: Any) -> Any:
        async def rotate_session(**kwargs: Any) -> Any:
            started.set()
            await release.wait()
            return await original(**kwargs)

        return rotate_session

    chat.rotate = pausing
    turn = asyncio.create_task(chat.turn("two"))
    await started.wait()
    turn.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await turn

    chat.rotate = None
    await chat.turn("three")
    assert chat.session.session_id != "session-hooks"
    assert llm.rebinds == [("session-hooks", chat.session.session_id)]
    assert _anchors(llm.requests[-1]) == [("assistant", "r2")]


@pytest.mark.asyncio
async def test_a_stop_after_the_answer_skips_the_rotation(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2", compactions=("native summary",)),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")
    cancel = asyncio.Event()

    original = CompactionStrategy.native_compaction_result

    async def stopped(self: Any, *args: Any, **kwargs: Any) -> Any:
        cancel.set()
        return await original(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(CompactionStrategy, "native_compaction_result", stopped)
        output = await chat.turn("two", cancel_event=cancel)

    assert output.content == "Second."
    assert chat.session.session_id == "session-hooks"
    assert llm.rebinds == []


async def _compact(chat: Chat, how: str) -> Any:
    loop = chat.loop()
    if how == "idle":
        result = await loop.run_idle_checkpoint_compaction(
            conversation=chat.conversation, session=chat.session, agent=chat.agent, min_events=1
        )
    else:
        dispatcher = CommandDispatcher(
            session_factory=chat.factory,
            session_manager=loop.session_manager,
            session_cache=loop.session_cache,
            compaction_strategy=loop.compaction_strategy,
            providers=loop.providers,
            pause_waiter=PauseWaiter(),
            notification_service=None,
            turn_scheduler=SimpleNamespace(
                _agent_loop=loop,
                is_busy=lambda *_a, **_k: False,
                has_active_turn=lambda *_a, **_k: False,
            ),
            skill_runtime_factory=chat.runtime_factory,
        )
        result = await dispatcher._handle_compact(
            chat.conversation, chat.session, chat.agent, OWNER
        )
    await chat.follow()
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["command", "idle"])
@pytest.mark.parametrize("works", [True, False], ids=["harness", "fallback"])
async def test_a_requested_compaction_uses_the_harness_and_rebinds(
    factory,  # noqa: F811
    how: str,
    works: bool,
) -> None:
    llm = HarnessLLM(
        *(Reply(f"Answer {i}. " + "x" * 40_000, response_id=f"r{i}") for i in range(1, 5))
    )
    chat = Chat(factory, llm)
    for number in range(1, 5):
        await chat.turn(f"question {number}")
    if not works:
        llm.summary = RuntimeError("the harness cannot compact")

    await _compact(chat, how)

    ((messages, kwargs),) = llm.summary_calls[:1]
    assert kwargs["cognis_harness_compact"] is True
    assert "cognis_harness_after_compaction" in kwargs
    # The harness writes its own summary: nothing asks it to answer a prompt.
    assert "<context_compaction>" not in str(messages)
    assert _anchors(messages)[-1] == ("assistant", "r4")
    new = chat.session.session_id
    assert new != "session-hooks"
    assert llm.rebinds == [("session-hooks", new)]
    (summary,) = chat.summaries()
    assert ("harness summary" in summary["summary"]) is works

    llm.replies = [Reply("Continued.", response_id="r5")]
    await chat.turn("after")
    assert _anchors(llm.requests[-1])[-1][1] == "r4"


@pytest.mark.asyncio
async def test_a_summary_keeps_the_anchor_that_the_preserved_events_lost(factory) -> None:  # noqa: F811
    """Another model answered last, so only the summary can carry the harness response."""
    harness = HarnessLLM(Reply("Harness.", response_id="r1"))
    chat = Chat(factory, harness)
    await chat.turn("question 0")
    chat.llm = CognisLLM(*(Reply(f"Answer {i}. " + "x" * 40_000) for i in range(1, 4)))
    for number in range(1, 4):
        await chat.turn(f"question {number}")
    chat.llm = harness
    before = chat.session.session_id

    await _compact(chat, "command")

    (summary,) = chat.summaries()
    assert summary["harness_response_id"] == "r1"
    assert harness.rebinds == [(before, chat.session.session_id)]
    harness.replies = [Reply("Continued.", response_id="r2")]
    await chat.turn("after")
    assert _anchors(harness.requests[-1]) == [("system", "r1")]
    assert any("Answer 3." in text for text in _delta(harness.requests[-1], "r1"))


@pytest.mark.asyncio
async def test_the_harness_gets_the_state_it_must_reinject(factory) -> None:  # noqa: F811
    llm = HarnessLLM(Reply("First.", response_id="r1"), Reply("Second.", response_id="r2"))
    chat = Chat(factory, llm)
    await chat.turn("one")
    skill = (
        "<loaded_skill>\nName: Testing\nSkill ID: skill_test\n\nInstructions:\n{}\n</loaded_skill>"
    )
    chat.intaris.seed(
        "session-hooks",
        [
            {
                "type": "developer_message",
                "data": {
                    "role": "system",
                    "content": skill.format(text),
                    "source": "loaded_skill",
                    "context_injection": True,
                    "replayable": True,
                    "visibility": "agent_context",
                },
            }
            for text in ("Old instructions.", "Run focused tests.")
        ],
    )
    async with factory() as db:
        await queries.replace_conversation_todos(
            db,
            "conv-hooks",
            [{"content": "Fix the parser", "status": "in_progress"}],
            source_session_id="session-hooks",
        )
        await db.commit()

    await chat.turn("two")

    state = [message["content"] for message in llm.kwargs[-1]["cognis_harness_after_compaction"]]
    joined = "\n".join(state)
    assert "Run focused tests." in joined and "Old instructions." not in joined
    assert "Fix the parser" in joined
    assert sum("CURRENT POLICY SNAPSHOT" in item for item in state) == 1


@pytest.mark.asyncio
async def test_a_forked_child_reads_the_source_anchor_and_rebinds_only_itself(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="r1"),
        Reply("Second.", response_id="r2"),
        Reply("Child.", response_id="child-1", compactions=("child summary",)),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")
    await chat.turn("two")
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

    await loop.run_internal_child_session(
        child_session=child,
        conversation=chat.conversation,
        agent=chat.agent,
        prompt="Side question.",
        parent_session=chat.session,
        cancel_event=asyncio.Event(),
        execution_fence=_Fence(),
    )

    assert _anchors(llm.requests[-1]) == [("assistant", "r1"), ("assistant", "r2")]
    assert llm.kwargs[-1]["cognis_affinity_session_id"] == "session-hooks"
    assert llm.kwargs[-1]["cognis_session_id"] == "sess_fork_child"
    ((old, new),) = llm.rebinds
    assert old == "sess_fork_child" and new not in {"session-hooks", "sess_fork_child"}
    await chat.follow()
    assert chat.session.session_id == "session-hooks"
    async with factory() as db:
        assert (await queries.get_session_row(db, new)).previous_session_id == "sess_fork_child"


@pytest.mark.asyncio
async def test_a_delegated_child_completes_in_the_session_its_compaction_opened(factory) -> None:  # noqa: F811
    llm = HarnessLLM(
        Reply("First.", response_id="parent-1"),
        Reply(calls=("a",), response_id="c1"),
        Reply(calls=("b",), response_id="c2"),
        Reply("Finished.", response_id="c3", compactions=("child summary",)),
    )
    chat = Chat(factory, llm)
    await chat.turn("one")
    loop = chat.loop()
    child = await loop.session_manager.create_child_session(
        chat.session,
        mode="delegate",
        task_description="Check the parser",
        agent_id="agent-hooks",
        effective_agent_id="agent-hooks",
        session_id="sess_child",
    )

    output = await loop._run_child_session(
        child_session=child,
        conversation=chat.conversation,
        agent=chat.agent,
        task_description="Check the parser",
        parent_intaris_session_id="session-hooks",
        parent_session=chat.session,
    )

    # The rotated session holds a copy of the answer; the parent gets it once.
    assert output.content.count("Finished.") == 1
    # The child starts its own harness session: nothing of the parent anchors it.
    assert _anchors(llm.requests[1]) == []
    ((old, new),) = llm.rebinds
    assert old == "sess_child"
    async with factory() as db:
        rotated = await queries.get_session_row(db, new)
        assert rotated.status == "completed"
        assert rotated.parent_session_id == "session-hooks"
        assert (await queries.get_session_row(db, "session-hooks")).status != "completed"
    calls = [event["data"]["call_id"] for event in chat.events(new) if event["type"] == "tool_call"]
    assert calls == ["b"]
    await chat.follow()
    assert chat.session.session_id == "session-hooks"


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_owner", ["harness", "cognis"])
async def test_each_fallback_candidate_follows_its_own_context_owner(
    factory,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    usage_capture: Any,
    primary_owner: str,
) -> None:
    """Real route recovery between a harness and an ordinary model."""
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *_: 0)
    owners = {
        "primary": primary_owner,
        "backup": "cognis" if primary_owner == "harness" else "harness",
    }
    # Enough evidence for the backup's own trigger, but not yet for a cognis primary's,
    # whose accepted projections would be part of the history the harness reads.
    windows = {"harness": WINDOW, "cognis": COGNIS_WINDOW}
    tool_results = 30 if primary_owner == "harness" else 8
    async with factory() as db:
        for provider_id, owner in owners.items():
            await queries.create_llm_provider(
                db,
                provider_id=provider_id,
                display_name=provider_id,
                location="controller",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={
                    "preset": "openai",
                    "models": [
                        {
                            "model_id": f"{provider_id}-model",
                            "max_input_tokens": windows[owner],
                            "context_window": windows[owner],
                            "max_output_tokens": 1_024,
                            "supports_responses_api": False,
                            "context_owner": owner,
                        }
                    ],
                },
            )
        await db.commit()
    await InferenceRouteStore(factory).save(
        NamedRouteConfig(
            name="mixed",
            targets=[
                {"provider_id": "primary", "model": "primary-model", "priority": 0},
                {"provider_id": "backup", "model": "backup-model", "priority": 1},
            ],
            recovery={"max_retries_per_target": 0},
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    script = HarnessLLM(*(Reply(calls=(f"call_{i}",)) for i in range(tool_results)), Reply("Done."))
    sent: list[tuple[str, list[dict[str, Any]], dict[str, Any]]] = []

    async def transport(_self: Any, messages: Any, model: Any = None, **kwargs: Any):
        owner = owners[kwargs["provider_id"]]
        sent.append((owner, [dict(message) for message in messages], kwargs))
        # The primary fails once all evidence is there, so the backup answers.
        results = sum(message["role"] == "tool" for message in messages)
        if kwargs["provider_id"] == "primary" and results == tool_results:
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        async for chunk in script.stream_generate(messages, **kwargs):
            if owner == "harness":
                chunk["harness"] = {"response_id": f"r{len(sent)}", "compactions": []}
            yield chunk

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", transport)
    chat = Chat(
        factory,
        LLMService(factory, usage_capture=usage_capture),
        model="cognis/mixed",
        output_size=45_000,
    )

    if primary_owner == "cognis":
        # Native items of an earlier model bind other models, but not a harness.
        chat.intaris.seed(
            "session-hooks",
            [
                {"type": "user_message", "data": {"content": "Earlier.", "role": "user"}},
                {
                    "type": "assistant_message",
                    "data": {
                        "content": "Earlier answer.",
                        "responses_output_items": [
                            {
                                "type": "reasoning",
                                "id": "rs_1",
                                "summary": [],
                                "encrypted_content": "opaque",
                            }
                        ],
                    },
                },
            ],
        )

    output = await chat.turn("one")

    assert output.content == "Done."
    served = dict((owner, messages) for owner, messages, _ in sent[-2:])
    assert set(served) == {"harness", "cognis"}
    assert "encrypted_content" not in str(served["harness"])
    if primary_owner == "harness":
        assert any(PLACEHOLDER in str(message) for message in served["cognis"])
    assert chat.llm.count_messages_tokens(served["harness"], "gpt-4o") > WINDOW
    assert not any(PLACEHOLDER in str(message) for message in served["harness"])
    for owner, messages, kwargs in sent:
        if owner == "harness":
            assert _harness_keys(kwargs) == {
                "cognis_harness_after_compaction",
                "cognis_harness_cache_ttl",
            }
            assert not kwargs.get("cache_breakpoint_index")
        else:
            assert "harness_response_id" not in json.dumps(messages, default=str)
            assert _harness_keys(kwargs) == set()

    if primary_owner == "cognis":
        # The service starts from the primary's options; its native chain stays there.
        async def prepare(candidate: Any) -> PreparedInference:
            return PreparedInference(sent[-1][1], {})

        script.replies = [Reply("Direct.")]
        async for _ in chat.llm.stream_generate(
            sent[-1][1],
            model="cognis/mixed",
            acting_user_email=OWNER,
            cognis_prepare_candidate=prepare,
            cognis_anthropic_request_context={"chain": "primary"},
            cognis_anthropic_continuation_required=True,
        ):
            pass
        assert [owner for owner, _, _ in sent[-2:]] == ["cognis", "harness"]
        assert "cognis_anthropic_continuation_required" in sent[-2][2]
        assert not any(key.startswith("cognis_anthropic") for key in sent[-1][2])
