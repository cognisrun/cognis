from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from pypdf import PdfReader

from cognis.core.daily_brief_contract import (
    persisted_daily_brief_is_valid,
    tool_call_fingerprint,
    validate_daily_brief_deliverable,
)
from cognis.models.deliverable import (
    PULSE_DAILY_SKELETON,
    normalize_required_rich_payload,
    rich_render_metadata,
)
from cognis.rendering.deliverables import render_pdf_bytes, render_standalone_html


def scheduled_edition() -> dict[str, Any]:
    """Two independent article groups with materialized images and provenance."""
    data = deepcopy(PULSE_DAILY_SKELETON)
    data["type"] = "pulse"
    data["title"] = "Daily edition"
    blocks = data["blocks"]
    for group, accordion in enumerate(blocks[4]["blocks"]):
        accordion["items"] = []
        for index in range(3):
            n = group * 3 + index + 1
            ref, title = f"item-{n}", f"Harbour update {n}"
            url = f"https://example.org/article/{n}"
            data["sources"].append(
                {"id": ref, "title": title, "url": url, "number": len(data["sources"]) + 1}
            )
            accordion["items"].append(
                {
                    "type": "card",
                    "title": title,
                    "variant": "visual",
                    "source_id": ref,
                    "url": url,
                    "citations": [ref],
                    "content": f"Pier {n} opens. [Source]({url})",
                    "media": {
                        "artifact_id": f"art_{n:032x}",
                        "alt": f"Pier {n}",
                        "source_url": url,
                    },
                }
            )
    chart = deepcopy(blocks[5]["blocks"][0])
    chart["title"] = "Tide heights"
    blocks[5]["blocks"].append(chart)
    return normalize_required_rich_payload(data)[0]


@pytest.mark.asyncio
async def test_daily_v13_edition() -> None:
    data = scheduled_edition()
    evidence = {f"art_{n:032x}": f"https://example.org/article/{n}" for n in range(1, 7)}
    assert not validate_daily_brief_deliverable(
        action="rich:pulse",
        format_name="rich",
        rich=data,
        validation_fingerprint_present=True,
        executed_tool_names=[],
        materialized_artifact_evidence=evidence,
    )
    meta = rich_render_metadata(data)
    assert meta["pulse_version"] == 2
    assert meta["pulse_quality"]["article_count"] == 6
    meta["daily_brief_contract"] = {
        "version": 13,
        "validated_payload_fingerprint": tool_call_fingerprint("write_deliverable", data),
    }
    row = SimpleNamespace(
        deliverable_id="daily",
        owner_email="alice@example.org",
        version=1,
        format="rich",
        title="Daily",
        content="",
        content_hash="",
        rich_hash="",
        rich_payload=data,
        render_metadata=meta,
        export_metadata={},
    )
    assert persisted_daily_brief_is_valid(row, contract_version=13)
    pdf = await render_pdf_bytes(render_standalone_html(row, render_target="pdf"))
    text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
    assert all(f"Harbour update {i}" in text for i in range(1, 7))
    assert "Tide heights" in text
