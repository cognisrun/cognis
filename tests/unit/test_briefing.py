from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from pypdf import PdfReader

from cognis.models.deliverable import (
    PULSE_DAILY_SKELETON,
    RichPayloadValidationError,
    normalize_rich_payload,
    rich_render_metadata,
)
from cognis.rendering.deliverables import render_pdf_bytes, render_standalone_html


def edition() -> dict[str, Any]:
    cards = [
        dict(
            type="card",
            variant="news",
            title=f"Train {i}",
            outlet="Harbour Post",
            source_id=str(i),
            published_at="2026-02-01T04:00:00Z",
            content="The coast line opens. Travellers save an hour.",
        )
        for i in range(3)
    ]
    cards[0]["lead"] = True
    return dict(
        type="pulse",
        title="Morning edition",
        metadata=dict(
            presentation="pulse",
            pulse_variant="daily",
            pulse_version=3,
            edition_at="2026-02-01T07:00:00+01:00",
        ),
        blocks=[
            dict(
                type="callout",
                variant="focus",
                title="Book seats",
                content="Call today.",
                deadline="09:00",
            ),
            cards[0],
            dict(type="card_grid", blocks=cards[1:]),
            dict(type="source_list"),
        ],
        sources=[
            dict(id=str(i), title=f"Train {i}", url=f"https://example.org/{i}") for i in range(3)
        ],
    )


@pytest.mark.parametrize("version", [2, 3])
def test_daily_editions(version: int) -> None:
    payload, _ = normalize_rich_payload(
        edition() if version == 3 else deepcopy(PULSE_DAILY_SKELETON)
    )
    assert rich_render_metadata(payload)["pulse_version"] == version


def test_reject_undated_zone() -> None:
    data = edition()
    data["blocks"][1]["published_at"] = "2026-02-01T05:00"
    with pytest.raises(RichPayloadValidationError, match="published_at"):
        normalize_rich_payload(data)


@pytest.mark.asyncio
async def test_briefing_export() -> None:
    data = edition()
    data["number_format"] = {"locale": "cs-CZ"}
    for i, card in enumerate(data["blocks"][2]["blocks"]):
        card["content"] = "More information. " * 130 + f"Ending {i}."
    payload, _ = normalize_rich_payload(data)
    row = SimpleNamespace(
        deliverable_id="sample",
        owner_email="alice@example.org",
        version=1,
        format="rich",
        title="Brief",
        content="",
        content_hash="",
        rich_hash="",
        rich_payload=payload,
        render_metadata={},
        export_metadata={},
    )
    html = render_standalone_html(row)
    assert "Harbour Post · před 2 h" in html and "Rozhodnout do" in html
    assert "04:00 +0000" in html
    assert "neděle 1. února · 07:00" in html
    result = await render_pdf_bytes(render_standalone_html(row, render_target="pdf"))
    pages = [page.extract_text() for page in PdfReader(BytesIO(result.content)).pages]
    assert len(pages) > 1
    assert "[1]" not in pages[0].split("References")[0].split("Train 0", 1)[-1].split("Train 1")[0]
    for i in range(2):
        assert any(f"Train {i + 1}" in p and f"Ending {i}" in p for p in pages)
