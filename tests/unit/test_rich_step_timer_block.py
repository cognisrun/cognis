"""Step timer block contract: scaling text, validation, bindings and export fallbacks."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cognis.channels.rich_markdown import render_rich_markdown
from cognis.core.rich_evaluation import evaluate_job
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_standalone_html
from cognis.rendering.rich_step_timer import format_amount, format_clock, scale_text

FIXTURE = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "rich_step_timer_scaling.json").read_text()
)
STEPS = [
    {"at": 0, "label": "Bloom", "sub": "50 g, swirl gently", "target": 50},
    {"at": 45, "label": "Second pour", "sub": "+50 g in circles until 1:00", "target": 100},
    {"at": 180, "label": "Drawdown", "target": 250, "end": True},
]
DOSE = {"type": "number", "min": 5, "max": 60, "default": 15}
BOUND_SUMMARIES = [
    {"bind": "{{ [{'label': 'Dose', 'value': params.dose}] }}"},
    {"query": "SELECT 'Dose' AS label, $dose || ' g' AS value, 1 AS ignored"},
]
BOUND_SCALES = [
    {"bind": "{{ {'base': 1, 'value': params.dose} }}"},
    {"base": 1, "value": {"bind": "{{ params.dose }}"}},
    {"query": "SELECT 1 AS base, $dose AS value"},
]


@pytest.mark.parametrize("case", FIXTURE["scale_text"], ids=lambda case: case["text"])
def test_text_scaling_matches_the_shared_fixture(case: dict[str, Any]) -> None:
    assert (
        scale_text(case["text"], case["factor"], case["unit"], case["decimal"]) == case["expected"]
    )


@pytest.mark.parametrize("case", FIXTURE["format_clock"], ids=lambda case: str(case["seconds"]))
def test_clock_text_matches_the_shared_fixture(case: dict[str, Any]) -> None:
    assert format_clock(case["seconds"]) == case["expected"]


@pytest.mark.parametrize("case", FIXTURE["format_amount"], ids=lambda case: str(case["value"]))
def test_amount_text_matches_the_shared_fixture(case: dict[str, Any]) -> None:
    assert format_amount(case["value"], case["decimal"]) == case["expected"]


def _row(payload: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        deliverable_id="dlv_" + "a" * 32,
        owner_email="owner@example.com",
        version=1,
        format="rich",
        title="Brew",
        content="Brew",
        content_hash="h",
        rich_hash="h",
        rich_payload=payload,
        render_metadata={},
        export_metadata={},
    )


def test_a_step_timer_normalizes_and_keeps_only_given_fields() -> None:
    payload, _ = normalize_required_rich_payload(
        {
            "blocks": [
                {
                    "type": "step_timer",
                    "title": "V60",
                    "steps": STEPS,
                    "target_unit": "g",
                    "scale": {"base": 15, "value": 20},
                    "summary": [
                        {"label": "Dose", "value": "15 g"},
                        {"label": "Ratio", "value": 16},
                    ],
                },
                {
                    "type": "step_timer",
                    "steps": {"query": "SELECT 0 AS at, 'Go' AS label"},
                    "scale": {"bind": "{{ {'base': 15, 'value': params.dose} }}"},
                },
            ],
            "params": {"dose": {"type": "number", "min": 5, "max": 60, "default": 15}},
            "data_sources": {},
        }
    )
    first, second = payload["blocks"]
    assert first["steps"] == STEPS
    assert first["scale"] == {"base": 15, "value": 20}
    assert "target_unit" in first
    assert second == {
        "type": "step_timer",
        "steps": {"query": "SELECT 0 AS at, 'Go' AS label"},
        "scale": {"bind": "{{ {'base': 15, 'value': params.dose} }}"},
    }


@pytest.mark.parametrize("summary", BOUND_SUMMARIES, ids=["bind", "query"])
def test_step_timer_accepts_summary_definitions(summary: dict[str, str]) -> None:
    block = {"type": "step_timer", "steps": STEPS, "summary": summary}
    payload, _ = normalize_required_rich_payload({"params": {"dose": DOSE}, "blocks": [block]})
    assert payload["blocks"][0]["summary"] == summary


@pytest.mark.parametrize("scale", BOUND_SCALES, ids=["bind", "nested-bind", "query"])
def test_step_timer_accepts_scale_definitions(scale: dict[str, Any]) -> None:
    block = {"type": "step_timer", "steps": STEPS, "scale": scale}
    payload, _ = normalize_required_rich_payload({"params": {"dose": DOSE}, "blocks": [block]})
    assert payload["blocks"][0]["scale"] == scale


def _evaluate_timer(tmp_path: Path, **fields: Any) -> dict[str, Any]:
    payload, _ = normalize_required_rich_payload(
        {
            "params": {"dose": DOSE},
            "blocks": [{"type": "step_timer", "steps": STEPS, **fields}],
        }
    )
    result = evaluate_job(
        {
            "now": "2026-03-10T00:00:00Z",
            "sources": {},
            "directory": str(tmp_path),
            "params": {"dose": 20},
            "payload": payload,
        }
    )
    return cast(dict[str, Any], result["blocks"]["$.blocks[0]"])


@pytest.mark.parametrize(
    ("summary", "expected"), zip(BOUND_SUMMARIES, [20, "20 g"], strict=True), ids=["bind", "query"]
)
def test_step_timer_evaluates_summary_pills(
    tmp_path: Path, summary: dict[str, str], expected: int | str
) -> None:
    block = _evaluate_timer(tmp_path, summary=summary)
    assert block["status"] == "fresh", block
    assert block["fields"]["summary"] == [{"label": "Dose", "value": expected}]


def test_step_timer_rejects_a_summary_binding_that_does_not_yield_pills(tmp_path: Path) -> None:
    block = _evaluate_timer(tmp_path, summary={"bind": "{{ {'bind': 'not pills'} }}"})
    assert (block["status"], block["error"]) == ("failed", "binding_failed")


@pytest.mark.parametrize("scale", BOUND_SCALES, ids=["bind", "nested-bind", "query"])
def test_step_timer_evaluates_scale(tmp_path: Path, scale: dict[str, Any]) -> None:
    block = _evaluate_timer(tmp_path, scale=scale)
    assert block["status"] == "fresh", block
    assert block["fields"]["scale"] == {"base": 1, "value": 20}


def test_invalid_resolved_scale_is_a_block_error(tmp_path: Path) -> None:
    block = _evaluate_timer(tmp_path, scale={"base": 1, "value": {"bind": "{{ -params.dose }}"}})
    assert block["status"] == "failed"
    assert block["error"] == "binding_failed"


@pytest.mark.parametrize(
    ("block", "path"),
    [
        ({"type": "step_timer"}, "$.blocks[0].steps"),
        ({"type": "step_timer", "steps": []}, "$.blocks[0].steps"),
        (
            {"type": "step_timer", "steps": [{"at": 30, "label": "A"}, {"at": 10, "label": "B"}]},
            "$.blocks[0].steps",
        ),
        ({"type": "step_timer", "steps": [{"at": -1, "label": "A"}]}, "$.blocks[0].steps"),
        ({"type": "step_timer", "steps": [{"at": 0, "label": ""}]}, "$.blocks[0].steps"),
        (
            {"type": "step_timer", "steps": [{"at": 0, "label": "A", "html": "<b>"}]},
            "$.blocks[0].steps",
        ),
        (
            {"type": "step_timer", "steps": STEPS, "scale": {"base": 0, "value": 20}},
            "$.blocks[0].scale",
        ),
        (
            {"type": "step_timer", "steps": STEPS, "summary": [{"label": "Dose", "value": 15}] * 9},
            "$.blocks[0].summary",
        ),
        (
            {"type": "step_timer", "steps": STEPS, "target_unit": "two words"},
            "$.blocks[0].target_unit",
        ),
        ({"type": "step_timer", "steps": STEPS, "autostart": True}, "$.blocks[0].autostart"),
    ],
)
def test_malformed_step_timers_are_rejected_with_a_path(block: dict[str, Any], path: str) -> None:
    with pytest.raises(RichPayloadValidationError) as caught:
        normalize_required_rich_payload({"blocks": [block]})
    assert (caught.value.reason, caught.value.path) == ("invalid_step_timer_block", path)


def test_the_write_tool_schema_offers_the_step_timer_block() -> None:
    from cognis.tools.builtin.workflow import _GENERIC_RICH_BLOCK_SCHEMA

    assert "step_timer" in _GENERIC_RICH_BLOCK_SCHEMA["properties"]["type"]["enum"]


def _scaled_payload(language: str) -> dict[str, Any]:
    payload, _ = normalize_required_rich_payload(
        {
            "language": language,
            "blocks": [
                {
                    "type": "step_timer",
                    "title": "V60",
                    "steps": STEPS,
                    "scale": {"base": 15, "value": 20},
                    "summary": [{"label": "Dose", "value": "20 g"}],
                }
            ],
        }
    )
    return payload


@pytest.mark.parametrize("target", ["html", "pdf"])
def test_static_exports_list_the_scaled_steps(target: str) -> None:
    page = render_standalone_html(_row(_scaled_payload("en")), render_target=target)
    steps = page[page.index('class="block block-timeline block-steps block-step-timer"') :]
    steps = steps[: steps.index("</section>")]
    assert steps.count("<li>") == 3
    assert "<strong>Bloom</strong><small>0:00 · 66.7 g</small>" in steps
    assert "<small>0:45 · 133.3 g</small>" in steps
    assert "<small>3:00 · 333.3 g</small>" in steps
    assert "66.7 g, swirl gently" in steps
    assert "+66.7 g in circles until 1:00" in steps
    assert "Dose: 20 g" in steps
    assert "Total 333.3 g" in steps


async def test_the_rendered_pdf_lists_the_scaled_steps_in_order() -> None:
    from io import BytesIO

    from pypdf import PdfReader

    from cognis.rendering.deliverables import render_pdf_bytes

    page = render_standalone_html(_row(_scaled_payload("en")), render_target="pdf")
    pdf = await render_pdf_bytes(page)
    text = "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
    positions = [text.index(part) for part in ("Bloom", "Second pour", "Drawdown", "Total 333.3 g")]
    assert positions == sorted(positions)
    assert "0:45" in text
    assert "133.3 g" in text
    assert "66.7 g, swirl gently" in text


def test_a_czech_export_uses_a_decimal_comma() -> None:
    page = render_standalone_html(_row(_scaled_payload("cs")))
    assert "<small>0:00 · 66,7 g</small>" in page
    assert "Celkem 333,3 g" in page


def test_markdown_export_lists_the_scaled_steps() -> None:
    text = render_rich_markdown(
        _scaled_payload("en"),
        title="Brew",
        full_view_link=None,
        deliverable_id="dlv_" + "a" * 32,
        fallback_text="Brew",
    )
    assert "Bloom — 0:00 · 66.7 g: 66.7 g, swirl gently" in text
    assert "Drawdown — 3:00 · 333.3 g" in text
    assert "Total 333.3 g" in text
