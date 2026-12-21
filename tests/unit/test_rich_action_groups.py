"""Action choice groups: alternatives a reader decides between with one run."""

from __future__ import annotations

from typing import Any

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.models.rich_actions import ActionDefinition


def _payload(group: Any) -> dict[str, Any]:
    option = {"label": "Write now", "chat": "Write the draft now.", "group": group}
    return {
        "actions": {"write": option, "skip": {**option, "label": "Skip"}},
        "blocks": [{"type": "actions", "items": [{"run": "write"}, {"run": "skip"}]}],
    }


def test_group_is_kept_on_every_declared_alternative() -> None:
    payload, _ = normalize_required_rich_payload(_payload("draft"))

    assert payload["actions"]["write"]["group"] == "draft"
    assert payload["actions"]["skip"]["group"] == "draft"


def test_group_must_be_a_bounded_identifier() -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(_payload("not a name"))


def test_an_ungrouped_definition_keeps_its_serialized_shape() -> None:
    # Inline workflow IDs hash the full dump, so an unset group must not appear in it.
    definition = ActionDefinition.model_validate({"label": "Ask", "chat": "Explain."})

    assert definition.model_dump(mode="json") == {
        "label": "Ask",
        "description": None,
        "confirm": False,
        "inputs": {},
        "require_any": [],
        "workflow": None,
        "chat": "Explain.",
        "limit_per_minute": None,
        "optimistic": None,
        "undo": None,
    }
