"""Every tool call of one model response gets exactly one result.

Calls can be settled before dispatch (a suppressed duplicate, an unknown earlier
outcome, the call ceiling, malformed arguments), and a call can cancel the rest of
its batch. Whatever combination happens, the next request and every later turn
must find one result per call: a second one makes the history unreplayable.

The turns run through ``AgentLoop.run_step`` with the real context assembler over
an in-memory event log. In ``native`` mode the fake model builds the real native
Anthropic request, which rejects a call with no result or with two.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.core.agent_loop import (
    CHAT_POLICY,
    WORKFLOW_POLICY,
    AgentLoop,
    PauseWaiter,
    SessionLock,
    StepContext,
)
from cognis.core.context import ContextAssembler
from cognis.core.session_cache import SessionCache
from cognis.models.agent import AgentDefinition, AgentLLMConfig
from cognis.models.tool import NativeToolDefinition, ToolCall, ToolResult, ToolSource
from cognis.models.workflow import StepDefinition
from cognis.providers.llm.anthropic.contracts import AnthropicNativeEnvelope
from cognis.providers.llm.anthropic.integration import (
    NATIVE_REQUEST_CONTEXT_KWARG,
    NATIVE_TOOL_BUNDLE_KWARG,
    build_native_chain,
    build_native_request,
)
from cognis.providers.memory.backends import MemoryBackends
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.test_agent_loop import (
    _NoopEventBus,
    _NoopRememberQueue,
    _NoopSessionManager,
)
from tests.unit.test_context_assembler import _conversation, _Memory, _session, _SessionManager
from tests.unit.test_context_projection_run_step import (
    _ReplicaIntaris,
    _ToolOutputStore,
    _UnderestimatingTokenizerLLM,
)
from tests.unit.test_native_account_replay import provider

Call = tuple[str, str, dict[str, Any] | str]

OTHER_REPOSITORY = "/workspace/other"
PUBLISH = {"path": "/workspace/current/report.md"}
NOTE = {"text": "remember the milk"}
FLAKY = {"text": "outcome lost"}


def _bash(call_id: str = "call_bash") -> Call:
    """A command in a repository whose instructions the model has not read yet."""
    return call_id, "bash", {"command": "make test", "workdir": OTHER_REPOSITORY}


class _CutOff(list[Call]):
    """A batch whose response hit the model's output limit."""


class _ScriptedLLM(_UnderestimatingTokenizerLLM):
    """Answers with the scripted responses: a batch of calls or closing text."""

    def __init__(self, responses: list[list[Call] | str], *, native: bool) -> None:
        super().__init__()
        self.responses = list(responses)
        # The (model, provider) the route resolves to; requests go to it.
        self.target = ("claude-test", "anthropic")
        if native:
            self.prepare_anthropic_native_chain = self._prepare_chain

    async def _prepare_chain(self, **kwargs: Any) -> dict[str, Any]:
        context, bundle = build_native_chain(
            provider=provider(kwargs["provider_id"]),
            model=kwargs["model"],
            model_info=kwargs["model_info"],
            exposed_tools=kwargs["tools"],
            alias_map=kwargs["alias_map"],
            stable_id_map=kwargs["stable_id_map"],
            argument_alias_map=kwargs["argument_alias_map"],
            thinking=kwargs["thinking"],
            credential_ref="$credential:anthropic-oauth",
        )
        return {
            NATIVE_REQUEST_CONTEXT_KWARG: context.to_dict(),
            NATIVE_TOOL_BUNDLE_KWARG: bundle.to_dict(),
        }

    async def resolve_model_target(self, **_: object) -> tuple[str, str]:
        return self.target

    async def stream_generate(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        self.requests.append([dict(message) for message in messages])
        native = NATIVE_REQUEST_CONTEXT_KWARG in kwargs
        if native:
            model, provider_id = self.target
            build_native_request(
                provider=provider(provider_id),
                model=model,
                model_info=await self.get_model_info(model),
                messages=messages,
                request_kwargs=kwargs,
                credential_ref="$credential:anthropic-oauth",
            )
        response = self.responses.pop(0)
        if isinstance(response, str):
            yield {"choices": [{"delta": {"content": response}, "finish_reason": "stop"}]}
            return
        yield {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": index,
                                "id": call_id,
                                "function": {
                                    "name": name,
                                    "arguments": arguments
                                    if isinstance(arguments, str)
                                    else json.dumps(arguments),
                                },
                            }
                            for index, (call_id, name, arguments) in enumerate(response)
                        ]
                    },
                    "finish_reason": "length" if isinstance(response, _CutOff) else "tool_calls",
                }
            ],
            **({"anthropic_native_envelope": self._envelope(response, kwargs)} if native else {}),
        }

    @staticmethod
    def _envelope(response: list[Call], kwargs: dict[str, Any]) -> dict[str, Any]:
        context = kwargs[NATIVE_REQUEST_CONTEXT_KWARG]
        return AnthropicNativeEnvelope(
            native_blocks=tuple(
                {
                    "type": "tool_use",
                    "id": call_id,
                    "name": name,
                    "input": arguments if isinstance(arguments, dict) else {},
                }
                for call_id, name, arguments in response
            ),
            stop_reason="max_tokens" if isinstance(response, _CutOff) else "tool_use",
            stop_details={},
            usage={},
            pending_client_message_id=None,
            pending_server_message_id=None,
            bundle_fingerprint=kwargs[NATIVE_TOOL_BUNDLE_KWARG]["fingerprint"],
            provider_fingerprint=context["chain_id"],
            model_fingerprint=context["model"],
            thinking_fingerprint=context["thinking_fingerprint"],
        ).to_dict()


class _Router:
    """Runs every admitted call; the outcome of a ``FLAKY`` note is unknown."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.arguments: list[dict[str, Any]] = []

    @staticmethod
    def _is_non_bypassable(_name: str, non_bypassable: bool) -> bool:
        return non_bypassable

    async def execute(self, tool_call: ToolCall, *_: object, **__: object) -> ToolResult:
        self.executed.append(tool_call.call_id)
        self.arguments.append(tool_call.arguments)
        if tool_call.arguments == FLAKY:
            return ToolResult(
                output='{"status":"outcome_unknown"}',
                is_error=True,
                metadata={"uncertain": True, "ambiguity": {"call_id": tool_call.call_id}},
            )
        return ToolResult(output=f"done: {tool_call.call_id}")


class _ProjectExecutor:
    """Only ``OTHER_REPOSITORY`` has project instructions."""

    async def tool_execute(
        self, tool_call: ToolCall, timeout_seconds: int | None = None
    ) -> ToolResult:
        del timeout_seconds
        assert tool_call.name == "_project_context_probe"
        if not str(tool_call.arguments.get("path") or "").startswith(OTHER_REPOSITORY):
            return ToolResult(output="none")
        return ToolResult(
            output="loaded",
            metadata={
                "project_context": {
                    "status": "loaded",
                    "project_root": OTHER_REPOSITORY,
                    "working_directory": OTHER_REPOSITORY,
                    "source_path": f"{OTHER_REPOSITORY}/AGENTS.md",
                    "content": "Run the focused tests.",
                    "content_hash": "other-hash",
                }
            },
        )


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    for name in ("bash", "bash_kill", "artifact_publish", "save_note"):
        registry.register(
            RegisteredTool(
                definition=NativeToolDefinition(
                    name=name,
                    description=name,
                    parameters={"type": "object", "properties": {}},
                    source=ToolSource(type="executor"),
                    read_only=False,
                ),
                handler=None,
            )
        )
    return registry


async def _run_turn(
    intaris: _ReplicaIntaris,
    llm: _ScriptedLLM,
    *,
    turn_id: str,
    max_tool_calls: int = 100,
    exhausted_deliverable_step: bool = False,
    notification_service: Any = None,
    on_tool_result: Any = None,
) -> tuple[Any, _Router]:
    """Run one turn on a freshly started replica that knows only the event log.

    ``exhausted_deliverable_step`` runs a workflow step that already failed twice to
    write its required deliverable, instead of a chat turn.
    """

    session = _session()
    cache = SessionCache(intaris)
    router = _Router()
    loop = AgentLoop(
        providers=SimpleNamespace(memory=MemoryBackends({}), llm=llm, guardrails=intaris),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=ContextAssembler(
            memory=MemoryBackends({"mnemory": _Memory()}),
            guardrails=intaris,
            llm=llm,
            session_cache=cache,
            session_manager=_SessionManager(),
        ),
        compaction_strategy=SimpleNamespace(preserve_turns=2),
        tool_router=router,
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
        tool_output_store=_ToolOutputStore(),
        default_max_tool_calls_per_turn=max_tool_calls,
    )
    loop.notification_service = notification_service
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt="", allow_questions=True),
        session=session,
        conversation=_conversation(),
        agent=AgentDefinition(
            agent_id="agent-1",
            owner_email=session.user_email,
            name="Agent",
            llm_config=AgentLLMConfig(model="claude-test", max_tokens=4_096),
        ),
        policy=WORKFLOW_POLICY if exhausted_deliverable_step else CHAT_POLICY,
        interaction_mode="step_requests",
        user_message="Run the release checks.",
        turn_id=turn_id,
        system_initiated=False,
        tool_registry=_registry(),
        executor_connection=_ProjectExecutor(),
        workspace_root="/workspace/current",
        working_directory="/workspace/current",
    )
    if exhausted_deliverable_step:
        for _ in range(2):
            ctx.deterministic_deliverable_failures.record_rejection("same invalid document")
    try:
        output = await loop.run_step(ctx, on_tool_result=on_tool_result)
    finally:
        await cache.aclose()
    return output, router


def _recorded_results(intaris: _ReplicaIntaris) -> dict[str, list[dict[str, Any]]]:
    results: dict[str, list[dict[str, Any]]] = {}
    for event in intaris.events:
        if event["type"] == "tool_result":
            results.setdefault(event["data"]["call_id"], []).append(event["data"])
    return results


def _reasons(intaris: _ReplicaIntaris, batch: list[Call]) -> dict[str, list[str]]:
    recorded = _recorded_results(intaris)
    reasons: dict[str, list[str]] = {}
    for call_id, _, _ in batch:
        reasons[call_id] = []
        for data in recorded.get(call_id, []):
            try:
                payload = json.loads(data["result"])
            except json.JSONDecodeError:
                payload = {}
            reasons[call_id].append(str(payload.get("reason", "executed")))
    return reasons


def _results_sent(request: list[dict[str, Any]]) -> Counter[str]:
    return Counter(
        str(message.get("tool_call_id")) for message in request if message.get("role") == "tool"
    )


EXECUTED = "executed"
CANCELLED = "project_instructions_loaded"
REPEATED = "duplicate_tool_call_same_turn_lineage"
REPEATED_IN_BATCH = "duplicate_tool_call_same_cycle"
UNKNOWN_EARLIER = "previous_identical_call_outcome_unknown"
MALFORMED = "invalid_json"

_PRODUCTION_BATCH: list[Call] = [
    ("call_kill", "bash_kill", {"shell_id": "shell_1"}),
    _bash(),
    ("call_republish", "artifact_publish", PUBLISH),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False], ids=["native", "generic"])
@pytest.mark.parametrize(
    ("batch", "max_tool_calls", "expected"),
    [
        pytest.param(
            _PRODUCTION_BATCH,
            100,
            {"call_kill": EXECUTED, "call_bash": CANCELLED, "call_republish": REPEATED},
            id="repeat-of-an-earlier-call",
        ),
        pytest.param(
            [_bash(), ("call_reissue", "save_note", FLAKY)],
            100,
            {"call_bash": CANCELLED, "call_reissue": UNKNOWN_EARLIER},
            id="earlier-outcome-unknown",
        ),
        pytest.param(
            [("call_note", "save_note", NOTE), _bash(), ("call_note_again", "save_note", NOTE)],
            100,
            {
                "call_note": EXECUTED,
                "call_bash": CANCELLED,
                "call_note_again": REPEATED_IN_BATCH,
            },
            id="repeat-within-the-batch",
        ),
        pytest.param(
            [_bash(), ("call_note", "save_note", NOTE), ("call_kill", "bash_kill", {})],
            3,
            {"call_bash": CANCELLED, "call_note": CANCELLED, "call_kill": CANCELLED},
            id="over-the-call-ceiling",
        ),
        pytest.param(
            [
                ("call_republish", "artifact_publish", PUBLISH),
                ("call_note", "save_note", NOTE),
                _bash(),
                ("call_reissue", "save_note", FLAKY),
                ("call_note_again", "save_note", NOTE),
                ("call_kill", "bash_kill", {}),
                _bash("call_bash_again"),
            ],
            100,
            {
                "call_republish": REPEATED,
                "call_note": EXECUTED,
                "call_bash": CANCELLED,
                "call_reissue": UNKNOWN_EARLIER,
                "call_note_again": REPEATED_IN_BATCH,
                "call_kill": CANCELLED,
                "call_bash_again": REPEATED_IN_BATCH,
            },
            id="everything-at-once",
        ),
    ],
)
async def test_a_cancelled_batch_leaves_one_result_per_call(
    batch: list[Call], max_tool_calls: int, expected: dict[str, str], native: bool
) -> None:
    """Production, 27 December 2026: a repeated call was suppressed, then loading
    project instructions cancelled it again. No later request could be built."""

    intaris = _ReplicaIntaris([])
    first = [("call_publish", "artifact_publish", PUBLISH), ("call_flaky", "save_note", FLAKY)]
    llm = _ScriptedLLM([first, batch, "Checked."], native=native)

    output, router = await _run_turn(
        intaris, llm, turn_id="turn_checks", max_tool_calls=max_tool_calls
    )

    assert _reasons(intaris, batch) == {call_id: [reason] for call_id, reason in expected.items()}
    assert router.executed == [
        "call_publish",
        "call_flaky",
        *(call_id for call_id, reason in expected.items() if reason == EXECUTED),
    ]
    assert output.content == "Checked."

    follow_up = _ScriptedLLM(["Continued."], native=native)
    output, _ = await _run_turn(intaris, follow_up, turn_id="turn_next")

    assert output.content == "Continued."
    for request in (llm.requests[-1], follow_up.requests[-1]):
        sent = _results_sent(request)
        assert {call_id: sent[call_id] for call_id in expected} == dict.fromkeys(expected, 1)


@pytest.mark.asyncio
async def test_a_malformed_call_after_the_cancelling_one_keeps_its_single_result() -> None:
    batch: list[Call] = [_bash(), ("call_broken", "save_note", '{"text": "unterminated')]
    intaris = _ReplicaIntaris([])
    llm = _ScriptedLLM([batch, "Checked."], native=False)

    output, router = await _run_turn(intaris, llm, turn_id="turn_checks")

    assert output.content == "Checked."
    assert router.executed == []
    assert _reasons(intaris, batch) == {"call_bash": [CANCELLED], "call_broken": [MALFORMED]}


SHARED = "call_0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("batch", "executed", "results"),
    [
        pytest.param(
            [(SHARED, "save_note", NOTE), (SHARED, "save_note", {"text": "call home"})],
            [NOTE, {"text": "call home"}],
            ["done", "done"],
            id="different-calls",
        ),
        pytest.param(
            [(SHARED, "save_note", NOTE), (SHARED, "save_note", NOTE)],
            [NOTE],
            ["done", REPEATED_IN_BATCH],
            id="one-call-sent-twice",
        ),
        pytest.param(
            [_bash(SHARED), (SHARED, "save_note", NOTE), (SHARED, "save_note", NOTE)],
            [],
            [CANCELLED, CANCELLED, REPEATED_IN_BATCH],
            id="cancelled-batch",
        ),
        pytest.param(
            [
                (SHARED, "save_note", '{"text": "first'),
                (SHARED, "save_note", '{"text": "the second'),
                ("call_note", "save_note", NOTE),
            ],
            [NOTE],
            [MALFORMED, MALFORMED, "done"],
            id="malformed-calls",
        ),
        pytest.param(
            _CutOff(
                [
                    (SHARED, "save_note", '{"text": "first'),
                    (SHARED, "save_note", '{"text": "the second'),
                    ("call_note", "save_note", NOTE),
                ]
            ),
            [],
            ["output limit"] * 3,
            id="cut-off-response",
        ),
    ],
)
async def test_calls_that_share_an_id_each_get_their_own_result(
    batch: list[Call], executed: list[dict[str, Any]], results: list[str]
) -> None:
    """Some OpenAI-compatible servers reuse one call ID within a response. Results
    are paired by ID, so on one ID they replaced or contradicted each other."""

    intaris = _ReplicaIntaris([])
    llm = _ScriptedLLM([batch, "Checked."], native=False)

    output, router = await _run_turn(intaris, llm, turn_id="turn_checks")

    assert output.content == "Checked."
    assert router.arguments == executed
    calls = [event["data"] for event in intaris.events if event["type"] == "tool_call"]
    recorded = _recorded_results(intaris)
    assert len({call["call_id"] for call in calls}) == len(calls) == len(batch)
    assert {call_id: len(found) for call_id, found in recorded.items()} == {
        call["call_id"]: 1 for call in calls
    }
    outputs = [found[0]["result"] for found in recorded.values()]
    for expected in set(results):
        assert sum(expected in text for text in outputs) == results.count(expected)

    follow_up = _ScriptedLLM(["Continued."], native=False)
    output, _ = await _run_turn(intaris, follow_up, turn_id="turn_next")

    assert output.content == "Continued."
    assert set(_results_sent(follow_up.requests[-1]).values()) == {1}
    assert len(_results_sent(follow_up.requests[-1])) == len(batch)


class _AnsweredQuestions:
    """The owner answers every question at once."""

    async def create_question(self, **_: object) -> SimpleNamespace:
        return SimpleNamespace(notification_type="step_input")

    async def activate_question(self, _notification_id: str) -> None:
        return None

    async def wait_for_resolution(self, *_: object, **__: object) -> SimpleNamespace:
        return SimpleNamespace(
            decision="answer",
            data={"answers": [{"question_id": "day", "custom_answer": "Monday"}]},
        )

    async def mark_orphaned(self, *_: object, **__: object) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False], ids=["native", "generic"])
async def test_a_step_continues_from_an_answer_whose_live_delivery_timed_out(
    native: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler for an unanswered question used to record a second result.

    Like after a timed-out delivery of any other tool's result, the step continues
    from its history: the answer is there, and the call it never reached did not run.
    """

    async def setting(_db: object, _key: str, default: object = None) -> object:
        return default

    undelivered = ["call_ask"]

    async def deliver(call_id: str, *_: object, **__: object) -> None:
        if call_id in undelivered:
            undelivered.remove(call_id)
            raise TimeoutError

    monkeypatch.setattr("cognis.core.agent_loop.get_setting_value", setting)
    question = {"id": "day", "question": "Which day?", "allow_custom": True}
    intaris = _ReplicaIntaris([])
    llm = _ScriptedLLM(
        [
            [
                ("call_ask", "step_request_questions", {"questions": [question]}),
                ("call_note", "save_note", NOTE),
            ],
            "Booked for Monday.",
        ],
        native=native,
    )

    output, router = await _run_turn(
        intaris,
        llm,
        turn_id="turn_ask",
        notification_service=_AnsweredQuestions(),
        on_tool_result=deliver,
    )

    assert (output.content, output.error) == ("Booked for Monday.", None)
    assert router.executed == []
    (recorded,) = _recorded_results(intaris)["call_ask"]
    assert "Monday" in recorded["result"]
    assert json.dumps(llm.requests[-1]).count("Monday") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [True, False], ids=["native", "generic"])
async def test_a_step_ended_by_step_complete_settles_the_calls_it_never_reached(
    native: bool,
) -> None:
    """The step fails on its second identical invalid deliverable; a call after
    ``step_complete`` in the same response used to stay without any result."""

    batch: list[Call] = [
        ("call_complete", "step_complete", {"summary": "Finished."}),
        ("call_note", "save_note", NOTE),
        ("call_note_again", "save_note", NOTE),
    ]
    intaris = _ReplicaIntaris([])
    llm = _ScriptedLLM([batch], native=native)

    output, router = await _run_turn(
        intaris, llm, turn_id="turn_step", exhausted_deliverable_step=True
    )

    assert output.outcome.reason == "deliverable_validation_exhausted"
    assert router.executed == []
    assert _reasons(intaris, batch) == {
        "call_complete": ["deliverable_validation_exhausted"],
        "call_note": ["tool_batch_ended"],
        "call_note_again": [REPEATED_IN_BATCH],
    }
