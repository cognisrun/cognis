"""The Copy button of an `actions` block: authoring, evaluation and static output."""

from __future__ import annotations

from typing import Any

import pytest

from cognis.core.rich_evaluation import evaluate_job
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload


def _payload(copy_text: Any, **block: Any) -> dict[str, Any]:
    return {
        "title": "Recap",
        "data_sources": {"lines": {"artifact": "art_" + "1" * 32}},
        "params": {"area": {"type": "enum", "options": ["all", "team"], "default": "all"}},
        "actions": {"refresh": {"label": "Refresh", "workflow": "wf_refresh"}},
        "blocks": [{"type": "actions", "copy_text": copy_text, **block}],
    }


def _evaluated(tmp_path: Any, copy_text: Any, params: dict[str, Any] | None = None) -> Any:
    source = tmp_path / "lines.csv"
    source.write_text('n,area,line\n2,team,"- Second, with a comma"\n1,all,- First\n')
    payload, _ = normalize_required_rich_payload(_payload(copy_text, items=[{"run": "refresh"}]))
    result = evaluate_job(
        {
            "payload": payload,
            "sources": {"lines": {"path": str(source), "format": "csv"}},
            "params": params or {},
            "directory": str(tmp_path),
            "timezone": "UTC",
            "now": "2026-12-15T09:00:00+00:00",
        }
    )
    return result["blocks"]["$.blocks[0]"]


def test_a_query_gives_the_text_for_the_chosen_param(tmp_path: Any) -> None:
    query = {
        "query": "SELECT string_agg(line, chr(10) ORDER BY n) AS value FROM lines "
        "WHERE $area = 'all' OR area = $area"
    }

    assert _evaluated(tmp_path, query)["fields"] == {"copy_text": "- First\n- Second, with a comma"}
    assert _evaluated(tmp_path, query, {"area": "team"})["fields"] == {
        "copy_text": "- Second, with a comma"
    }


def test_no_text_keeps_the_other_buttons(tmp_path: Any) -> None:
    block = _evaluated(tmp_path, {"query": "SELECT line AS value FROM lines WHERE n = 9"})

    assert (block["status"], block["fields"]) == ("fresh", {"copy_text": None})


@pytest.mark.parametrize(
    "query",
    [
        "SELECT line AS value FROM lines",
        "SELECT line FROM lines WHERE n = 1",
        "SELECT n AS value FROM lines WHERE n = 1",
        "SELECT repeat('x', 20001) AS value",
    ],
    ids=["two rows", "no value column", "not text", "too long"],
)
def test_a_query_that_is_not_one_text_fails_its_block(tmp_path: Any, query: str) -> None:
    assert _evaluated(tmp_path, {"query": query})["status"] == "failed"


def test_a_panel_may_hold_only_the_copy_button() -> None:
    payload, _ = normalize_required_rich_payload(_payload("Yesterday\n- I shipped it."))

    assert payload["blocks"][0] == {"type": "actions", "copy_text": "Yesterday\n- I shipped it."}


@pytest.mark.parametrize("copy_text", [7, ["a"], "x" * 20_001])
def test_other_values_are_refused(copy_text: Any) -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(_payload(copy_text))


def test_a_panel_without_text_still_needs_items() -> None:
    payload = _payload(None)
    del payload["blocks"][0]["copy_text"]
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(payload)
