"""A running turn follows a route edit that changes its Anthropic model or account.

The loop resolves the route before every model call. When the route's model (or
the account it is bound to) changes between two calls of one turn, the next
request must go out for the new target instead of failing the turn with
"Anthropic native continuation identity mismatch".

The turn runs through ``AgentLoop.run_step``; the fake model builds the real
native Anthropic request for the target the route currently resolves to.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from cognis.models.config import ModelInfo
from cognis.providers.llm.anthropic.contracts import AnthropicNativeEnvelope
from cognis.providers.llm.anthropic.integration import (
    NATIVE_REQUEST_CONTEXT_KWARG,
    NATIVE_TOOL_BUNDLE_KWARG,
)
from tests.unit.test_context_projection_run_step import _ReplicaIntaris
from tests.unit.test_tool_batch_settlement import NOTE, _run_turn, _ScriptedLLM


class _RouteEditedDuringTurn(_ScriptedLLM):
    """The route moves to ``edited`` while the first tool call runs."""

    def __init__(self, responses: list[Any], *, edited: tuple[str, str]) -> None:
        super().__init__(responses, native=True)
        self.edited = edited
        self.chain_targets: list[tuple[str, str]] = []

    async def stream_generate(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        context = kwargs[NATIVE_REQUEST_CONTEXT_KWARG]
        self.chain_targets.append((context["model"], context["provider_id"]))
        async for chunk in super().stream_generate(messages, **kwargs):
            yield chunk
        self.target = self.edited


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edited",
    [("claude-other", "anthropic"), ("claude-test", "anthropic-backup")],
    ids=["model-changed", "account-changed"],
)
async def test_a_route_edit_between_two_calls_does_not_fail_the_turn(
    edited: tuple[str, str],
) -> None:
    """Production, 26 and 30 December 2026: a route moved to another model and every
    turn running on it failed at its next model call."""

    intaris = _ReplicaIntaris([])
    llm = _RouteEditedDuringTurn([[("call_note", "save_note", NOTE)], "Checked."], edited=edited)

    output, router = await _run_turn(intaris, llm, turn_id="turn_route_edit")

    assert output.error is None
    assert output.content == "Checked."
    assert router.executed == ["call_note"]
    assert llm.chain_targets == [("claude-test", "anthropic"), edited]


class _PausedThenEdited(_RouteEditedDuringTurn):
    """The first response pauses a server-side turn; the route may then move."""

    async def get_model_info(self, model: str | None, **_: object) -> ModelInfo:
        info = await super().get_model_info(model)
        return info.model_copy(update={"supports_pause_turn": True})

    async def stream_generate(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        if self.chain_targets:
            async for chunk in super().stream_generate(messages, **kwargs):
                yield chunk
            return
        context = kwargs[NATIVE_REQUEST_CONTEXT_KWARG]
        self.chain_targets.append((context["model"], context["provider_id"]))
        self.requests.append([dict(message) for message in messages])
        envelope = AnthropicNativeEnvelope(
            native_blocks=({"type": "text", "text": "Searching."},),
            stop_reason="pause_turn",
            stop_details={},
            usage={},
            pending_client_message_id=None,
            pending_server_message_id=None,
            bundle_fingerprint=kwargs[NATIVE_TOOL_BUNDLE_KWARG]["fingerprint"],
            provider_fingerprint=context["chain_id"],
            model_fingerprint=context["model"],
            thinking_fingerprint=context["thinking_fingerprint"],
        ).to_dict()
        yield {
            "choices": [{"delta": {"content": "Searching."}, "finish_reason": "stop"}],
            "anthropic_native_envelope": envelope,
        }
        self.target = self.edited


@pytest.mark.asyncio
async def test_a_paused_turn_continues_on_its_own_target() -> None:
    intaris = _ReplicaIntaris([])
    llm = _PausedThenEdited(["Found it."], edited=("claude-test", "anthropic"))

    output, _ = await _run_turn(intaris, llm, turn_id="turn_paused")

    assert output.error is None
    assert output.content.endswith("Found it.")
    assert llm.chain_targets == [("claude-test", "anthropic")] * 2


@pytest.mark.asyncio
async def test_a_paused_turn_ends_when_the_route_moves_to_another_model() -> None:
    """The paused provider turn belongs to the old model; no other model continues it."""

    intaris = _ReplicaIntaris([])
    llm = _PausedThenEdited(["Found it."], edited=("claude-other", "anthropic"))

    output, _ = await _run_turn(intaris, llm, turn_id="turn_paused")

    assert (output.outcome.status, output.outcome.reason) == (
        "failed",
        "pause_turn_target_changed",
    )
    assert llm.chain_targets == [("claude-test", "anthropic")]
    # The paused response stays in the history a retry continues from.
    assert [
        event["data"]["content"] for event in intaris.events if event["type"] == "assistant_message"
    ] == ["Searching."]


class _ReasoningTurnedOffDuringTurn(_ScriptedLLM):
    """The operator turns reasoning off for the same model while a tool runs.

    Like the real provider, both the chain and each request derive their thinking
    from the model's current capabilities.
    """

    def __init__(self, responses: list[Any]) -> None:
        super().__init__(responses, native=True)
        self.reasoning = True
        self.thinking: list[Any] = []

    async def get_model_info(self, model: str | None, **_: object) -> ModelInfo:
        info = await super().get_model_info(model)
        return info.model_copy(update={"supports_reasoning": self.reasoning})

    def _thinking(self) -> dict[str, Any] | None:
        return {"type": "enabled", "budget_tokens": 1024} if self.reasoning else None

    async def _prepare_chain(self, **kwargs: Any) -> dict[str, Any]:
        return await super()._prepare_chain(**{**kwargs, "thinking": self._thinking()})

    async def stream_generate(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        thinking = self._thinking()
        self.thinking.append(thinking)
        async for chunk in super().stream_generate(messages, **kwargs, thinking=thinking):
            yield chunk
        self.reasoning = False


@pytest.mark.asyncio
async def test_turning_reasoning_off_for_the_same_model_does_not_fail_the_turn() -> None:
    intaris = _ReplicaIntaris([])
    llm = _ReasoningTurnedOffDuringTurn([[("call_note", "save_note", NOTE)], "Checked."])

    output, _ = await _run_turn(intaris, llm, turn_id="turn_reasoning")

    assert output.error is None
    assert output.content == "Checked."
    assert llm.thinking == [{"type": "enabled", "budget_tokens": 1024}, None]
