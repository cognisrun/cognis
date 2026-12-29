"""Proposal and work_list blocks: contract, evaluated rows and export fallbacks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cognis.channels.rich_markdown import render_rich_markdown
from cognis.core.rich_evaluation import evaluate_job
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_standalone_html

ROWS = [
    {"n": 1, "group": "Mail", "title": "Reply to the supplier", "meta": "draft", "mode": "ask"},
    {"n": 2, "group": "Mail", "title": "Archive the thread", "mode": "auto", "selected": False},
    {"n": 3, "title": "Add a calendar hold", "result": "failed", "reason": "Calendar offline"},
]
ROWS = [{**row, "proposal_id": "p1"} for row in ROWS]
APPLY = {
    "label": "Apply",
    "workflow": {"steps": [{"name": "apply", "type": "run", "prompt": "Apply it."}]},
    "inputs": {
        "proposal_id": {"type": "text", "max_length": 64},
        "selected": {"type": "enum", "multiple": True, "options": [1, 2, 3]},
    },
}
DISMISS = {
    "label": "Dismiss",
    "workflow": {"steps": [{"name": "dismiss", "type": "run", "prompt": "Dismiss it."}]},
    "inputs": {"proposal_id": {"type": "text", "max_length": 64}},
}


def _payload(block: dict[str, Any], **actions: Any) -> dict[str, Any]:
    return {
        "blocks": [{"type": "proposal", "apply": "apply", **block}],
        "actions": {"apply": APPLY, "dismiss": DISMISS, **actions},
    }


def _row(payload: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        deliverable_id="dlv_" + "b" * 32,
        owner_email="owner@example.com",
        version=1,
        format="rich",
        title="Proposal",
        content="Proposal",
        content_hash="h",
        rich_hash="h",
        rich_payload=payload,
        render_metadata={},
        export_metadata={},
    )


def test_a_proposal_with_literal_rows_normalizes() -> None:
    payload, _ = normalize_required_rich_payload(_payload({"rows": ROWS, "dismiss": "dismiss"}))
    # Defaults (mode ask) are not stored, like every other block field.
    assert payload["blocks"][0]["rows"] == [
        {key: value for key, value in row.items() if (key, value) != ("mode", "ask")}
        for row in ROWS
    ]
    assert payload["blocks"][0]["dismiss"] == "dismiss"


@pytest.mark.parametrize(
    ("block", "actions", "message"),
    [
        ({"rows": ROWS, "apply": "missing"}, {}, "apply must name a declared action"),
        ({"rows": ROWS, "dismiss": "missing"}, {}, "dismiss must name a declared action"),
        (
            {"rows": ROWS},
            {"apply": {**APPLY, "inputs": {"proposal_id": {"type": "text", "max_length": 64}}}},
            "exactly a text input proposal_id and a multiple enum input selected",
        ),
        (
            {"rows": ROWS},
            {
                "apply": {
                    **APPLY,
                    "inputs": {
                        "proposal_id": {"type": "text", "max_length": 64},
                        "selected": {"type": "enum", "options": [1]},
                    },
                }
            },
            "multiple enum input selected",
        ),
        (
            {"rows": ROWS},
            {
                "apply": {
                    **APPLY,
                    "inputs": {
                        "proposal_id": {"type": "text", "max_length": 64},
                        "selected": {"type": "enum", "multiple": True, "options": ["1"]},
                    },
                }
            },
            "options are row numbers",
        ),
        ({"rows": [ROWS[0], ROWS[0]]}, {}, "row n must be unique"),
        (
            {"rows": [{**ROWS[0], "proposal_id": "a"}, {**ROWS[1], "proposal_id": "b"}]},
            {},
            "one proposal_id",
        ),
        ({"rows": [{"n": 1, "title": "x", "mode": "later", "proposal_id": "p1"}]}, {}, "mode"),
        ({"rows": [{"n": 1, "title": "x"}]}, {}, "proposal_id"),
        ({"rows": [{"n": 1, "title": "x", "proposal_id": " "}]}, {}, "proposal_id"),
    ],
    ids=[
        "apply",
        "dismiss",
        "inputs",
        "single-enum",
        "string-options",
        "duplicate-n",
        "two-proposals",
        "mode",
        "no-proposal-id",
        "blank-proposal-id",
    ],
)
def test_a_proposal_rejects_what_apply_could_not_run(
    block: dict[str, Any], actions: dict[str, Any], message: str
) -> None:
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(_payload(block, **actions))


def _evaluate(tmp_path: Path, rows: dict[str, str]) -> dict[str, Any]:
    payload, _ = normalize_required_rich_payload(_payload({"rows": rows}))
    result = evaluate_job(
        {
            "now": "2026-03-10T00:00:00Z",
            "sources": {},
            "directory": str(tmp_path),
            "params": {},
            "payload": payload,
        }
    )
    return cast(dict[str, Any], result["blocks"]["$.blocks[0]"])


def test_query_rows_keep_the_proposal_columns_and_drop_nulls(tmp_path: Path) -> None:
    block = _evaluate(
        tmp_path,
        {
            "query": "SELECT 2 AS n, 'Archive' AS title, NULL AS meta, 'auto' AS mode, "
            "false AS selected, 'p1' AS proposal_id, 'internal' AS secret_column"
        },
    )
    assert block["status"] == "fresh", block
    assert block["fields"]["rows"] == [
        {"n": 2, "title": "Archive", "mode": "auto", "selected": False, "proposal_id": "p1"}
    ]


def test_query_rows_of_two_proposals_fail_the_block(tmp_path: Path) -> None:
    block = _evaluate(
        tmp_path,
        {"query": "SELECT * FROM (VALUES (1, 'a', 'p1'), (2, 'b', 'p2')) t(n, title, proposal_id)"},
    )
    assert block["status"] == "failed", block


def test_no_query_rows_leave_the_proposal_to_its_own_empty_state(tmp_path: Path) -> None:
    block = _evaluate(
        tmp_path, {"query": "SELECT 1 AS n, 'a' AS title, 'p1' AS proposal_id WHERE false"}
    )
    assert block["status"] == "fresh", block
    assert block["fields"] == {"rows": []}


@pytest.mark.parametrize("target", ["html", "pdf"])
def test_exports_list_rows_with_mode_and_result_and_no_toggles(target: str) -> None:
    payload, _ = normalize_required_rich_payload(
        {**_payload({"title": "Proposed actions", "rows": ROWS}), "number_format": {"locale": "cs"}}
    )
    html = render_standalone_html(_row(payload), render_target=target)
    section = html[html.index('class="block block-proposal"') :]
    section = section[: section.index("</section>")]
    assert "Reply to the supplier" in section and "draft" in section
    assert "Mail" in section  # group header
    assert "Po tvém potvrzení" in section  # ask
    assert "Nevybráno" in section  # selected false
    assert "Selhalo: Calendar offline" in section
    assert "<input" not in section and "<button" not in section


def test_markdown_lists_the_proposed_actions() -> None:
    payload, _ = normalize_required_rich_payload(_payload({"title": "Proposed", "rows": ROWS}))
    text = render_rich_markdown(
        payload,
        title="Proposal",
        full_view_link=None,
        deliverable_id="dlv_" + "b" * 32,
        fallback_text="Proposal",
    )
    assert "Reply to the supplier · draft" in text
    assert "Add a calendar hold · Calendar offline" in text


def test_a_work_list_normalizes_and_exports_only_a_note() -> None:
    payload, _ = normalize_required_rich_payload(
        {
            "blocks": [
                {"type": "work_list", "title": "Agents now", "limit": 5, "filter": {"agent": "a1"}}
            ]
        }
    )
    assert payload["blocks"][0] == {
        "type": "work_list",
        "title": "Agents now",
        "limit": 5,
        "filter": {"agent": "a1"},
    }
    html = render_standalone_html(_row(payload), render_target="html")
    assert "block-work-list" in html and "Agents now" in html


def test_a_work_list_that_hides_when_empty_prints_nothing() -> None:
    payload, _ = normalize_required_rich_payload(
        {"blocks": [{"type": "work_list", "title": "Agents now", "hide_when_empty": True}]}
    )
    html = render_standalone_html(_row(payload), render_target="html")
    assert "block-work-list" not in html and "Agents now" not in html


@pytest.mark.parametrize(
    "block",
    [
        {"type": "work_list", "limit": 0},
        {"type": "work_list", "filter": {}},
        {"type": "work_list", "x": 1},
    ],
    ids=["limit", "filter", "extra"],
)
def test_a_work_list_rejects_invalid_fields(block: dict[str, Any]) -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [block]})
