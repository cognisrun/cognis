"""The shared Rich look: metric cards, chart emphasis, hero dek binding and section links."""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from playwright.async_api import async_playwright
from pypdf import PdfReader

from cognis.core.rich_evaluation import evaluate_job
from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_pdf_bytes, render_standalone_html
from cognis.rendering.value_format import NumberFormat, metric_delta

NBSP = "\u00a0"


def _html(blocks: list[dict[str, Any]], *, render_target: str = "html") -> str:
    row = SimpleNamespace(
        deliverable_id="dlv_look",
        owner_email=None,
        version=1,
        format="rich",
        title="Look",
        content="Fallback",
        content_hash="content-hash",
        rich_hash="rich-hash",
        rich_payload={"blocks": blocks},
        render_metadata={},
        export_metadata={},
    )
    return render_standalone_html(row, render_target=render_target)


def _section_payload(section: dict[str, Any]) -> dict[str, Any]:
    return {"blocks": [{"type": "section", "blocks": [], **section}]}


def test_static_metric_keeps_its_unit_on_the_value_line_as_a_smaller_suffix() -> None:
    html = _html([{"type": "metric", "label": "Spent", "value": 1425, "unit": "suffix: EUR"}])

    assert f'1,425<span class="metric-unit joined">{NBSP}EUR</span>' in html


def test_a_numeric_delta_without_delta_unit_reads_in_the_metrics_unit() -> None:
    delta = metric_delta(
        {"value": 1425, "unit": "suffix: EUR", "delta": 86}, NumberFormat("en-US", None)
    )

    assert delta is not None
    assert delta.text == f"+86{NBSP}EUR"
    # An increase is only good or bad news when the author says so.
    assert delta.tone == "neutral"

    judged = metric_delta(
        {"value": 1425, "unit": "suffix: EUR", "delta": 86, "delta_unit": "value"},
        NumberFormat("en-US", None),
    )
    assert judged is not None
    assert judged.tone == "positive"


def test_a_bar_chart_highlights_only_its_last_category() -> None:
    chart = {
        "type": "chart",
        "spec_version": "cognis.chart.v1",
        "chart_type": "bar",
        "highlight": "last",
        "series": [
            {
                "id": "cost",
                "label": "Cost",
                "points": [{"x": year, "y": 100 + index} for index, year in enumerate("ABCD")],
            }
        ],
    }

    html = _html([chart])

    assert html.count('fill-opacity=".38"') == 3
    assert "fill-opacity" not in _html([{**chart, "highlight": None}])


def test_a_section_link_must_be_a_safe_url() -> None:
    link = {"label": "Add a car", "href": "#car"}
    payload = {"blocks": [{"type": "section", "title": "Cars", "link": link, "blocks": []}]}
    normalize_required_rich_payload(payload)

    with pytest.raises(RichPayloadValidationError, match="unsafe_rich_url"):
        normalize_required_rich_payload(
            {
                "blocks": [
                    {
                        "type": "section",
                        "title": "Cars",
                        "link": {**link, "href": "javascript:alert(1)"},
                    }
                ]
            }
        )

    html = _html([{"type": "section", "title": "Cars", "link": link, "blocks": []}])
    assert '<a class="section-link" href="#car">Add a car</a></h2>' in html


_REFUSED_SECTION_HREFS = (
    "/library",
    "//example.org/x",
    "#",
    "http://example.org/cars",
    "ftp://example.org/cars",
    "data:text/html,hi",
    "javascript:alert(1)",
    "https://",
    "cars",
    "#car\nx",
    "\u00a0#car",
)
_ALLOWED_SECTION_HREFS = (
    "#\ufeff",
    "https://example.org/cars",
    "mailto:cars@example.org",
    "tel:+420123456789",
    "#car",
)


@pytest.mark.parametrize("href", _REFUSED_SECTION_HREFS)
def test_a_section_link_is_only_https_mailto_tel_or_a_fragment(href: str) -> None:
    link = {"label": "Go", "href": href}
    with pytest.raises(RichPayloadValidationError, match="unsafe_rich_url"):
        normalize_required_rich_payload(_section_payload({"title": "Cars", "link": link}))
    # A stored payload that predates the rule renders no link rather than an unsafe one.
    assert 'class="section-link"' not in _html([{"type": "section", "title": "Cars", "link": link}])


@pytest.mark.parametrize("href", _ALLOWED_SECTION_HREFS)
def test_an_allowed_section_link_validates_and_renders(href: str) -> None:
    link = {"label": "Go", "href": href}
    normalize_required_rich_payload(_section_payload({"title": "Cars", "link": link}))

    html = _html([{"type": "section", "title": "Cars", "link": link}])
    # A link that leaves the document carries the external-link mark after its label.
    mark = "" if href.startswith("#") else '<span class="external-link-mark" .*?</span>'
    assert re.search(rf'<a class="section-link" href="{re.escape(href)}">Go{mark}</a></h2>', html)


def test_an_export_numbers_repeated_headings_across_pages_in_page_order() -> None:
    # The viewer resolves section links in this same id space (RichDeliverable.section-links test).
    row = SimpleNamespace(
        deliverable_id="dlv_" + "a" * 32,
        owner_email="alice@example.com",
        version=1,
        format="rich",
        title="Garage",
        content="",
        content_hash="hash",
        rich_hash="hash",
        rich_payload={
            "pages": [
                {
                    "id": "spring",
                    "title": "Spring",
                    "blocks": [{"type": "section", "title": "Costs", "blocks": []}],
                },
                {
                    "id": "autumn",
                    "title": "Autumn",
                    "blocks": [{"type": "section", "title": "Costs", "blocks": []}],
                },
            ]
        },
        render_metadata={},
        export_metadata={},
    )
    body = render_standalone_html(row).split("</style>")[-1]

    spring, autumn = body.index(">Spring<"), body.index(">Autumn<")
    assert spring < body.index('id="costs"') < autumn < body.index('id="costs-2"')


def test_a_section_link_needs_a_title_to_sit_beside() -> None:
    link = {"label": "Add a car", "href": "#car"}
    with pytest.raises(RichPayloadValidationError, match="invalid_section_link"):
        normalize_required_rich_payload(_section_payload({"link": link}))


def test_a_tab_keeps_its_section_link_beside_the_heading_that_replaces_its_title() -> None:
    item = {
        "type": "section",
        "title": "Cars",
        "link": {"label": "Add a car", "href": "#car"},
        "blocks": [{"type": "markdown", "content": "Two cars."}],
    }
    payload = {"blocks": [{"type": "tabs", "title": "Garage", "items": [item]}]}
    normalize_required_rich_payload(payload)

    html = _html(payload["blocks"])

    assert '<h3>Cars<a class="section-link" href="#car">Add a car</a></h3>' in html


def test_an_accordion_item_keeps_its_section_link_at_the_top_of_its_body() -> None:
    item = {
        "type": "section",
        "title": "Cars",
        "link": {"label": "Add a car", "href": "#car"},
        "blocks": [{"type": "markdown", "content": "Two cars."}],
    }
    payload = {"blocks": [{"type": "accordion", "title": "Garage", "items": [item]}]}
    normalize_required_rich_payload(payload)

    html = _html(payload["blocks"]).split("</style>")[-1]

    details = re.search(
        r"<details class=\"container-item accordion-item\".*?</details>", html, re.S
    )
    assert details
    assert re.search(
        r"</summary><p class=\"section-link-row\"><a class=\"section-link\" href=\"#car\">Add a car</a></p>",
        details.group(0),
    )


def test_a_nested_section_prints_its_link_in_its_own_heading() -> None:
    inner = {
        "type": "section",
        "title": "Service",
        "link": {"label": "Add record", "href": "#record"},
        "blocks": [],
    }

    html = _html([{"type": "section", "title": "Cars", "blocks": [inner]}])

    assert re.search(r"<h[3-6][^>]*>Service<a class=\"section-link\" href=\"#record\">", html)


def test_highlight_needs_a_bar_chart() -> None:
    points = [{"x": name, "y": index} for index, name in enumerate("AB")]
    series = [{"id": "s", "label": "S", "points": points}]
    base = {"type": "chart", "spec_version": "cognis.chart.v1", "series": series}

    for allowed in (
        {"chart_type": "bar"},
        {"chart_type": "grouped_bar"},
        {"chart_type": "stacked_bar"},
        # The legacy converter writes this pair; both renderers stack it.
        {"chart_type": "stacked_bar", "stack": True},
    ):
        normalize_required_rich_payload({"blocks": [{**base, **allowed, "highlight": "last"}]})
    # A `bar` with the stack flag is stacked in the viewer and grouped in the export.
    for refused in (
        {"chart_type": "line"},
        {"chart_type": "bar", "stack": True},
        {"chart_type": "grouped_bar", "stack": True},
    ):
        with pytest.raises(RichPayloadValidationError, match="invalid_chart_highlight"):
            normalize_required_rich_payload({"blocks": [{**base, **refused, "highlight": "last"}]})


def test_a_stacked_bar_chart_tints_every_segment_before_the_last_category() -> None:
    series = [
        {"id": name, "label": name, "points": [{"x": year, "y": 10 + index} for year in "ABC"]}
        for index, name in enumerate(("one", "two"))
    ]
    chart = {
        "type": "chart",
        "spec_version": "cognis.chart.v1",
        "chart_type": "stacked_bar",
        "series": series,
        "highlight": "last",
    }

    # Two series by three categories: both segments of the first two categories are tinted.
    assert _html([chart]).count('fill-opacity=".38"') == 4


def test_a_delta_polarity_can_be_authored_without_a_delta_unit() -> None:
    normalize_required_rich_payload(
        {
            "blocks": [
                {
                    "type": "metric",
                    "label": "M",
                    "value": 3,
                    "delta": 1,
                    "delta_polarity": "lower_is_better",
                }
            ]
        }
    )


def test_the_lead_hero_prints_an_aside_image_beside_the_title() -> None:
    pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    hero = {"type": "hero", "title": "Garage", "media": {"src": pixel, "alt": "Two cars"}}

    aside = _html([{**hero, "media": {**hero["media"], "placement": "aside"}}])
    plain = _html([hero])

    body = aside.split("</style>")[-1]
    # The image element itself, with its alt text, comes before the title.
    figure = re.search(r'media-placement-aside[^>]*>.*?<img[^>]*alt="Two cars"', body, re.S)
    assert figure and figure.start() < body.index("<h1>")
    assert "media-placement-aside" not in plain.split("</style>")[-1]


_PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


async def test_a_phone_hides_only_the_heros_aside_image() -> None:
    aside = {"src": _PIXEL, "alt": "", "placement": "aside", "credit": "Photo: Example"}
    html = _html(
        [
            {"type": "hero", "title": "Garage", "media": {**aside, "alt": "Lead"}},
            {"type": "card", "title": "Car", "content": "Blue.", "media": {**aside, "alt": "Car"}},
            {"type": "hero", "title": "Later", "media": {**aside, "alt": "Later hero"}},
        ]
    )
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            await page.set_content(html)
            visible = {
                alt: await page.locator(f'img[alt="{alt}"]').is_visible()
                for alt in ("Lead", "Car", "Later hero")
            }
            card_credit = (
                await page.locator(".block-card").get_by_text("Photo: Example").is_visible()
            )
        finally:
            await browser.close()

    assert visible == {"Lead": False, "Car": True, "Later hero": False}
    assert card_credit


async def _metric_pdf_fills(html: str) -> set[tuple[float, float, float]]:
    reader = PdfReader(BytesIO((await render_pdf_bytes(html)).content))
    found: set[tuple[float, float, float]] = set()
    for page in reader.pages:
        data = page.get_contents().get_data().decode("latin-1")
        for red, green, blue in re.findall(r"([\d.]+) ([\d.]+) ([\d.]+) (?:rg|RG)", data):
            found.add((round(float(red), 3), round(float(green), 3), round(float(blue), 3)))
    return found


def _rgb(hex_colour: str) -> tuple[float, float, float]:
    red, green, blue = (round(int(hex_colour[i : i + 2], 16) / 255, 3) for i in (1, 3, 5))
    return red, green, blue


_TONED_METRICS = [
    {"type": "metric", "label": "Paid", "value": 3, "tone": "positive"},
    {"type": "metric", "label": "Overdue", "value": 1, "tone": "critical"},
]


async def test_a_printed_metric_takes_its_fill_outline_and_tone_dots_from_the_palette() -> None:
    palette = {
        "--surface-raised": "#123456",
        "--line": "#654321",
        "--positive": "#0a7a3a",
        "--danger": "#a01010",
    }
    override = "".join(f"{name}: {value};" for name, value in palette.items())
    html = _html(_TONED_METRICS, render_target="pdf").replace(
        "</head>", f"<style>:root {{ {override} }}</style></head>", 1
    )

    fills = await _metric_pdf_fills(html)

    assert {_rgb(value) for value in palette.values()} <= fills


async def test_a_dark_reader_prints_metrics_with_the_light_palette() -> None:
    html = _html(_TONED_METRICS, render_target="pdf").replace(
        "<html lang=", '<html data-resolved-theme="dark" lang=', 1
    )
    assert 'data-resolved-theme="dark"' in html

    fills = await _metric_pdf_fills(html)

    # The light palette's raised surface, hairline and danger tone; none of the dark ones.
    assert {_rgb("#f8fafc"), _rgb("#cfd6dc"), _rgb("#b42318")} <= fills
    assert not {_rgb("#0d2032"), _rgb("#263d52"), _rgb("#fda4af")} & fills


def test_a_hero_dek_can_be_bound_to_a_query(tmp_path: Path) -> None:
    path = tmp_path / "garage.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE cars(id VARCHAR)")
        connection.execute("INSERT INTO cars VALUES ('a'), ('b')")
    query = "SELECT count(*) || ' cars, one thing coming up' AS value FROM garage.cars"
    payload, _warnings = normalize_required_rich_payload(
        {
            "data_sources": {"garage": {"artifact": "art_" + "0" * 32}},
            "blocks": [{"type": "hero", "title": "Garage", "dek": {"query": query}}],
        }
    )

    result = evaluate_job(
        {
            "payload": payload,
            "sources": {"garage": {"path": str(path), "format": "duckdb"}},
            "directory": str(tmp_path),
            "now": "2026-12-13T09:00:00+00:00",
            "params": {},
        }
    )

    assert result["blocks"]["$.blocks[0]"]["fields"] == {"dek": "2 cars, one thing coming up"}


@pytest.mark.parametrize(
    ("query", "content"),
    [
        (
            "SELECT '**' || count(*) || ' cars.** Two due.' AS value FROM garage.cars",
            "**2 cars.** Two due.",
        ),
        ("SELECT CAST(NULL AS VARCHAR) AS value", None),
    ],
    ids=["text", "null"],
)
def test_a_markdown_block_can_take_its_text_from_a_query(
    tmp_path: Path, query: str, content: str | None
) -> None:
    path = tmp_path / "garage.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE cars(id VARCHAR)")
        connection.execute("INSERT INTO cars VALUES ('a'), ('b')")
    payload, _warnings = normalize_required_rich_payload(
        {
            "data_sources": {"garage": {"artifact": "art_" + "0" * 32}},
            "blocks": [{"type": "markdown", "content": {"query": query}}],
        }
    )

    result = evaluate_job(
        {
            "payload": payload,
            "sources": {"garage": {"path": str(path), "format": "duckdb"}},
            "directory": str(tmp_path),
            "now": "2026-12-13T09:00:00+00:00",
            "params": {},
        }
    )

    assert result["blocks"]["$.blocks[0]"]["fields"] == {"content": content}


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 'a' AS text",
        "SELECT 1 AS value",
        "SELECT 'a' AS value UNION ALL SELECT 'b'",
    ],
    ids=["no-value-column", "not-text", "two-rows"],
)
def test_a_markdown_query_that_is_not_one_text_value_fails_its_block(
    tmp_path: Path, query: str
) -> None:
    payload, _warnings = normalize_required_rich_payload(
        {"blocks": [{"type": "markdown", "content": {"query": query}}]}
    )

    result = evaluate_job(
        {
            "payload": payload,
            "sources": {},
            "directory": str(tmp_path),
            "now": "2026-12-13T09:00:00+00:00",
            "params": {},
        }
    )

    block = result["blocks"]["$.blocks[0]"]
    assert (block["status"], block["error"], block["fields"]) == ("failed", "binding_failed", {})
    assert block["diagnostic"] == (
        "ValueError: markdown content query requires at most one row with a text value"
    )
