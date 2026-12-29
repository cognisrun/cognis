"""The bundled apps' model steps list only the tools they use; the rest stays searchable."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from cognis.models.tool import ToolDefinition, ToolSource
from cognis.models.workflow import StepDefinition, StepProfileMode
from cognis.tools.registry import RegisteredTool
from tests.unit.test_step_profile_enforcement import (
    _call,
    _RecordingRouter,
    _ScriptedLLM,
    _turn,
)
from tests.unit.test_step_profile_enforcement import _loop as scripted_loop
from tests.unit.test_tool_exposure_parity import _exposure_record, _registry, _task_step

APPS = Path(__file__).parents[2] / "cognis/system_skills"


def model_steps(path: str) -> dict[str, StepDefinition]:
    steps = json.loads((APPS / path).read_text())["steps"]
    return {s["name"]: StepDefinition.model_validate(s) for s in steps if s["type"] == "run"}


SWEEP = model_steps("work-board/sweep.json")
HANDLER = model_steps("journal/workflows/journal-handler.json")


def test_every_model_step_of_a_sweep_has_the_same_soft_profile() -> None:
    """Another profile would change the cached prompt prefix the steps share."""
    assert set(SWEEP) == {"skills", "skills_full", "enrich", "curate", "recap"}
    assert all(s.step_profile == SWEEP["skills"].step_profile for s in SWEEP.values())
    assert all(
        s.step_profile_mode == StepProfileMode.SOFT for s in (*SWEEP.values(), HANDLER["act"])
    )


@pytest.mark.parametrize("family", ["anthropic", "openai_responses"])
@pytest.mark.parametrize("step", [SWEEP["skills"], HANDLER["act"]], ids=["sweep", "handler"])
async def test_a_step_sends_far_fewer_schemas_and_loses_no_tool(
    step: StepDefinition, family: str, record_property: Any
) -> None:
    async def assembled(candidate: StepDefinition) -> tuple[set[str], set[str], set[str], int]:
        schemas: dict[str, dict[str, Any]] = {}
        record = await _exposure_record(_task_step(candidate, _registry()), family, schemas)
        size = sum(len(json.dumps(s, separators=(",", ":"))) for s in schemas.values())
        visible = set(record["visible_tool_ids"])
        names = {entry.rsplit(":", 1)[0] for entry in record["tools"]}
        return names, visible, set(record["hidden_searchable_tool_ids"]), size

    _, before_visible, before_hidden, before = await assembled(
        step.model_copy(update={"step_profile": None})
    )
    names, visible, hidden, after = await assembled(step)
    record_property("characters", f"{before} -> {after}")
    assert step.step_profile is not None
    listed = set(step.step_profile.tool_overrides.include)
    if "apply_patch" in names:  # this family edits files with it instead
        listed -= {"write", "edit"}
    assert listed <= names
    assert after < before / 3
    assert before_visible | before_hidden <= visible | hidden


@pytest.mark.parametrize("step", [SWEEP["skills"], HANDLER["act"]], ids=["sweep", "handler"])
async def test_a_tool_the_step_does_not_list_is_found_and_called(step: StepDefinition) -> None:
    mail = ToolDefinition(
        name="mcp_postbox__list_messages",
        description="List mail messages of a mailbox.",
        parameters={"type": "object", "properties": {}},
        source=ToolSource(type="intaris_mcp", server_name="postbox", raw_tool_name="list_messages"),
        category="mcp",
        read_only=True,
    )
    ctx = replace(_turn(StepProfileMode.SOFT), step_definition=step)
    ctx.tool_registry.register(RegisteredTool(definition=mail, handler=None))
    llm = _ScriptedLLM(
        [
            _call("search", "search_tools", {"query": "list mail messages"}),
            _call("mail", "call_tool", {"tool": mail.name, "arguments": {}}),
        ]
    )
    router = _RecordingRouter()

    output = await scripted_loop(llm, router).run_step(ctx)

    assert output is not None and output.error is None, output
    assert mail.name in json.dumps(llm.results["search"]["matches"])
    assert [name for name, _ in router.executed] == [mail.name]
    assert all(mail.name not in names for names in llm.tool_names)
