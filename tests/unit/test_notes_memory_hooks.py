# ruff: noqa: F811
"""The idle memory pass of a notes agent: its prompt and when it consolidates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cognis.models.agent import AgentCapabilities, AgentDefinition
from cognis.providers.memory.backends import MemoryBackends
from tests.unit.test_agent_hooks import (  # noqa: F401
    assign,
    factory,
    learning_events,
    runtime,
)

NOW = datetime.now(UTC)


def _stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Notes:
    def __init__(self, **usage: object) -> None:
        self.usage_value = {
            "notes": 10,
            "profile_notes": 2,
            "index_chars": 1_000,
            "index_budget_chars": 12_000,
            "profile_chars": 500,
            "profile_budget_chars": 6_000,
            "last_consolidated": _stamp(1),
            "first_written": _stamp(30),
            **usage,
        }
        self.marked: list[str] = []

    async def usage(self, agent_id: str, user_email: str) -> dict[str, object]:
        assert (agent_id, user_email) == ("agent-hooks", "owner@hooks.test")
        return self.usage_value

    async def mark_consolidated(self, agent_id: str, user_email: str, *, call_id: str) -> None:
        self.marked.append(call_id)


async def _idle_prompt(factory, backend: str, notes: _Notes) -> str:
    await assign(factory, hook_id="system:memory-consolidation")
    service = runtime(factory)
    service.providers.memory = MemoryBackends({"notes": notes})
    service.agent_registry = SimpleNamespace(
        get=AsyncMock(
            return_value=AgentDefinition(
                agent_id="agent-hooks",
                owner_email="owner@hooks.test",
                name="Hooks",
                capabilities=AgentCapabilities(memory_backend=backend),
            )
        )
    )
    service.providers.guardrails.streams["session-hooks"] = learning_events("chat")
    await service.scan()
    service.scheduler.submit_turn.assert_awaited_once()
    return service.scheduler.submit_turn.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("usage", "consolidates"),
    [
        ({}, False),
        ({"index_chars": 9_700}, True),
        ({"profile_chars": 4_900}, True),
        ({"last_consolidated": _stamp(8)}, True),
        ({"last_consolidated": None, "first_written": _stamp(3)}, False),
        ({"last_consolidated": None, "first_written": _stamp(8)}, True),
    ],
)
async def test_notes_agents_save_in_one_call_and_consolidate_when_due(factory, usage, consolidates):
    notes = _Notes(**usage)
    prompt = await _idle_prompt(factory, "notes", notes)
    assert "save all new notes in one memory_add call" in prompt
    assert "Use available Cognis memory search" not in prompt
    assert ("Consolidate your notes in this pass too" in prompt) is consolidates
    assert len(notes.marked) == (1 if consolidates else 0)


@pytest.mark.asyncio
async def test_other_backends_keep_the_generic_memory_prompt(factory):
    notes = _Notes(index_chars=11_000)
    prompt = await _idle_prompt(factory, "mnemory", notes)
    assert "Use available Cognis memory search and memory storage tools" in prompt
    assert "memory_add call" not in prompt
    assert notes.marked == []
