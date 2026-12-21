import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_rich_payload


def test_query_step_requires_single_choice() -> None:
    step = {"type": "enum", "options": {"query": "SELECT id AS value FROM src"}, "history": True}
    payload = {
        "type": "report",
        "title": "Choices",
        "timezone": "UTC",
        "data_sources": {"src": {"artifact": "art_" + "a" * 32}},
        "params": {"item": step},
        "blocks": [{"type": "select", "param": "item"}],
    }
    doc, _ = normalize_rich_payload(payload)
    assert doc and doc["params"]["item"]["history"]
    step["multiple"] = True
    with pytest.raises(RichPayloadValidationError):
        normalize_rich_payload(payload)


def test_steps_require_declared_choices() -> None:
    step = {"type": "enum", "options": ["pick", "review"], "history": True}
    rule = {"param": "step", "equals": "review"}
    payload = {
        "type": "report",
        "title": "Choices",
        "timezone": "UTC",
        "data_sources": {"src": {"artifact": "art_" + "a" * 32}},
        "params": {"step": step},
        "blocks": [
            {"type": "select", "param": "step"},
            {"type": "markdown", "content": "Review", "when": rule},
        ],
    }
    doc, _ = normalize_rich_payload(payload)
    assert doc and doc["params"]["step"]["history"]
    assert doc["blocks"][1]["when"] == rule
    rule["equals"] = "missing"
    with pytest.raises(RichPayloadValidationError):
        normalize_rich_payload(payload)
