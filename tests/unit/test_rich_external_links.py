"""Static exports mark links that leave the document with the external-link icon."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.deliverables import render_standalone_html


def _page(markdown: str, target: str, language: str = "en") -> str:
    payload, _ = normalize_required_rich_payload(
        {"language": language, "blocks": [{"type": "markdown", "content": markdown}]}
    )
    row = SimpleNamespace(
        deliverable_id="dlv_" + "a" * 32,
        owner_email="owner@example.com",
        version=1,
        format="rich",
        title="Links",
        content="Links",
        content_hash="h",
        rich_hash="h",
        rich_payload=payload,
        render_metadata={},
    )
    return render_standalone_html(row, render_target=target)


@pytest.mark.parametrize("target", ["html", "pdf"])
def test_absolute_links_get_the_icon_and_relative_links_do_not(target: str) -> None:
    page = _page(
        "[BBC](https://www.bbc.co.uk/news) and [Doc](#notes) and [Mail](mailto:alice@example.com)",
        target,
    )

    assert page.count('class="external-link-mark"') == 2
    assert 'href="https://www.bbc.co.uk/news">BBC<span class="external-link-mark"' in page
    assert 'href="#notes">Doc</a>' in page
    assert 'aria-label="(opens external site)"' in page


def test_the_icon_is_named_in_the_document_language() -> None:
    assert 'aria-label="(otevře externí web)"' in _page(
        "[ČT24](https://ct24.example.org)", "html", "cs"
    )
