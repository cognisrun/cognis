"""Author and revise a lesson through the public composition contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.core.deliverable_authoring import (
    resolve_deliverable_authoring,
    rich_action_for_presentation,
)
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.tools.builtin.workflow import WRITE_DELIVERABLE_TOOL
from cognis.tools.introspection import validate_available_tool_call


@pytest.fixture
def lesson() -> dict[str, Any]:
    return json.loads((Path(__file__).parents[1] / "fixtures/lesson.json").read_text())


@pytest.mark.parametrize("action", ["rich", "rich:explainer"])
async def test_publish_lesson(lesson: dict[str, Any], action: str) -> None:
    if action != "rich":
        lesson.pop("type")
    args = {"action": action, "payload": lesson}
    response = validate_available_tool_call([WRITE_DELIVERABLE_TOOL], "write_deliverable", args)
    assert response["valid"], response.get("errors")
    result = await resolve_deliverable_authoring(
        args,
        session_factory=None,
        artifact_store=None,
        owner_email="alice@example.org",
        conversation_id="lesson",
        agent_id="tutor",
    )
    assert result.rich and result.rich["metadata"]["presentation"] == "explainer"
    assert rich_action_for_presentation("explainer") == "rich:explainer"


@pytest.mark.parametrize("slot", range(6))
def test_missing_slot(lesson: dict[str, Any], slot: int) -> None:
    lesson["blocks"].pop(slot)
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(lesson)


def test_chart_complements_but_cannot_replace_practice() -> None:
    from cognis.core.rich_composition import composition_hints
    from cognis.rendering.rich_math import formulas

    lesson = json.loads((Path(__file__).parents[1] / "fixtures/entropy.json").read_text())
    payload, _ = normalize_required_rich_payload(lesson)
    assert not composition_hints(payload)
    assert (r"S=k_B\ln\Omega", True) in formulas(payload)
    lesson["blocks"].pop(-2)
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(lesson)


def test_alternative_and_math(lesson: dict[str, Any]) -> None:
    model = lesson["blocks"][1]
    original = model.pop("change_description")
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(lesson)
    model["change_description"] = original
    quiz = lesson["blocks"][4]
    quiz["math"] = True
    quiz["questions"][0]["solution"]["explanation"] = r"\(x^2\)"
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(lesson)
    lesson["audience"] = "high_school"
    normalize_required_rich_payload(lesson)


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("Baterie stojí $5 a žárovka $10.", True),
        (r"Proměnná \$x\$ zůstane textem.", True),
        ("Plocha je $x^2$.", False),
        ("Vzorec $$a+b$$ na řádku.", False),
        (r"Chybný vzorec $\href{x}{y}$ je taky vzorec.", False),
    ],
)
def test_young_audience_rejects_dollar_math(
    lesson: dict[str, Any], text: str, allowed: bool
) -> None:
    lesson["blocks"][3]["content"] = text
    if allowed:
        normalize_required_rich_payload(lesson)
        return
    with pytest.raises(RichPayloadValidationError) as error:
        normalize_required_rich_payload(lesson)
    assert error.value.reason == "math_not_allowed"
