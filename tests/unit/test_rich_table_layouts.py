"""data_table cards and list rows, empty states and the focus callout: contract and static export."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bs4 import BeautifulSoup
from pypdf import PdfReader

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload
from cognis.rendering.deliverables import render_pdf_bytes, render_standalone_html
from cognis.rendering.rich_visuals import ResolvedMedia
from cognis.rendering.table_cards import card_plan, column_definitions, link_parts

FIXTURE = Path(__file__).parent.parent / "fixtures" / "table_cards.json"
PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
ACTIONS = {
    "add_car": {
        "label": "Add a car",
        "workflow": {"steps": [{"name": "save", "type": "run", "prompt": "Save it."}]},
        "inputs": {"name": {"type": "text", "max_length": 40}},
    }
}


NO_ROW_ICON = {"icon_key": None, "color_key": None, "label_key": None, "expandable": False}


def _key(column: Any) -> str | None:
    return column["key"] if column else None


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text()), ids=lambda case: case["name"])
def test_card_plan_assigns_columns_to_roles(case: dict[str, Any]) -> None:
    plan = card_plan(case["block"], column_definitions(case["block"]))

    assert {
        "image": _key(plan.image),
        "title": _key(plan.title),
        "subtitle": _key(plan.subtitle),
        "status": _key(plan.status),
        "tone_key": plan.tone_key,
        "chips": [column["key"] for column in plan.chips],
        "trailing": _key(plan.trailing),
        "icon_key": plan.icon_key,
        "color_key": plan.color_key,
        "label_key": plan.label_key,
        "expandable": plan.expandable,
    } == {**NO_ROW_ICON, **case["plan"]}


def _table(**changes: Any) -> dict[str, Any]:
    block = {
        "type": "data_table",
        "row_key": "id",
        "rows": [
            {"id": "a", "name": "Wagon", "status": "Due soon", "tone": "warning", "km": 52000}
        ],
        "columns": [
            {"key": "id", "label": "Id"},
            {"key": "name", "label": "Car"},
            {"key": "status", "label": "Status"},
            {"key": "km", "label": "Odometer"},
        ],
    }
    block.update(changes)
    return block


def _normalize(*blocks: dict[str, Any]) -> dict[str, Any]:
    payload, _ = normalize_required_rich_payload({"actions": ACTIONS, "blocks": list(blocks)})
    return payload


@pytest.mark.parametrize(
    "changes",
    [
        {"layout": "cards", "title_column": "name", "chip_columns": ["km"]},
        {"layout": "list", "trailing_column": "km", "status_column": "status"},
        {"layout": "table"},
        {"layout": "news", "size_column": "status"},
        {"empty": {"title": "No cars", "body": "Add the first.", "run": "add_car"}},
        {
            "layout": "list",
            "expandable": True,
            "icon_column": "kind_icon",
            "color_column": "kind_hue",
            "icon_label_column": "kind",
        },
        {
            "title": "Cars",
            "icon": "scale",
            "color": "violet",
            "count": True,
            "hide_when_empty": True,
        },
    ],
)
def test_layout_fields_survive_authoring(changes: dict[str, Any]) -> None:
    block = _normalize(_table(**changes))["blocks"][0]

    assert all(block[key] == value for key, value in changes.items())


@pytest.mark.parametrize(
    ("changes", "path"),
    [
        ({"layout": "grid"}, "layout"),
        ({"title_column": "missing"}, "title_column"),
        ({"size_column": "status"}, "size_column"),
        ({"layout": "cards", "size_column": "status"}, "size_column"),
        ({"layout": "news", "size_column": "missing"}, "size_column"),
        ({"chip_columns": ["id", "name", "status", "km"]}, "chip_columns"),
        ({"chip_columns": ["id", "id"]}, "chip_columns"),
        ({"chip_columns": ["missing"]}, "chip_columns[0]"),
        ({"empty": {"title": "x", "run": "missing"}}, None),
        ({"empty": {"nothing": 1}}, "empty"),
        ({"empty": {}}, "empty"),
        ({"expandable": True}, "expandable"),
        ({"layout": "cards", "icon_column": "kind_icon"}, "icon_column"),
        ({"layout": "list", "expandable": "yes"}, "expandable"),
        ({"layout": "list", "color_column": ""}, "color_column"),
        ({"icon": "teapot"}, "icon"),
        ({"color": "mauve"}, "color"),
        ({"count": "yes"}, "count"),
        ({"hide_when_empty": 1}, "hide_when_empty"),
    ],
)
def test_invalid_layout_fields_fail_authoring(changes: dict[str, Any], path: str | None) -> None:
    with pytest.raises(RichPayloadValidationError) as exc:
        _normalize(_table(**changes))

    assert path is None or path in str(exc.value)


def test_focus_callout_run_must_name_a_declared_action() -> None:
    focus = {"type": "callout", "variant": "focus", "title": "Inspection due", "content": "Soon."}

    assert _normalize({**focus, "run": "add_car"})["blocks"][0]["run"] == "add_car"
    with pytest.raises(RichPayloadValidationError):
        _normalize({**focus, "run": "missing"})
    with pytest.raises(RichPayloadValidationError):
        _normalize({"type": "callout", "title": "Note", "content": "x", "run": "add_car"})


def _garage(**changes: Any) -> dict[str, Any]:
    shown, hidden = "art_" + "1" * 32, "art_" + "2" * 32
    return _table(
        rows=[
            {
                "id": "a",
                "photo": shown,
                "name": "Wagon",
                "status": "Due soon",
                "tone": "warning",
                "km": 52000,
                "oil": "Jun",
            },
            {
                "id": "b",
                "photo": hidden,
                "name": "Hatch",
                "status": "All good",
                "tone": "positive",
                "km": 31000,
                "oil": "May",
            },
        ],
        columns=[
            {
                "key": "photo",
                "label": "Photo",
                "format": "image",
                "images": [{"key": "media_" + "1" * 32}],
            },
            {"key": "name", "label": "Car", "priority": 1},
            {"key": "status", "label": "Status", "priority": 1},
            {"key": "km", "label": "Odometer", "priority": 1, "unit": "suffix: km"},
            {"key": "oil", "label": "Oil change", "priority": 2},
        ],
        **changes,
    )


def _render(block: dict[str, Any], target: str = "html", hosted: bool = False) -> BeautifulSoup:
    shown = "art_" + "1" * 32
    requested: list[str] = []

    def resolver(reference: object, _target: object) -> ResolvedMedia:
        requested.append(reference.ref_id)  # type: ignore[attr-defined]
        return ResolvedMedia(src=PIXEL, mime_type="image/png", filename="car.png")

    row = SimpleNamespace(
        deliverable_id="dlv_layouts",
        owner_email=None,
        version=1,
        format="rich",
        title="Garage",
        content="",
        content_hash="c",
        rich_hash="r",
        rich_payload={
            "actions": ACTIONS,
            "media_manifest": {
                "media_" + "1" * 32: {"artifact_ref": shown, "mime_type": "image/png"}
            },
            "blocks": [block],
        },
    )
    page = BeautifulSoup(
        render_standalone_html(
            row,
            media_resolver=resolver,
            render_target=target,
            page_media_resolver=resolver if hosted else None,
        ),
        "html.parser",
    )
    # Only the manifest image is requested: the second row's ref has no grant.
    assert set(requested) <= {"media_" + "1" * 32}
    assert "art_" + "1" * 32 not in str(page) and "art_" + "2" * 32 not in str(page)
    return page


def _news(**changes: Any) -> dict[str, Any]:
    block = _garage(layout="news", size_column="size")
    block["columns"] = [
        {"key": "size", "label": "Size"},
        {"key": "title", "label": "Title"},
        {"key": "outlet", "label": "Outlet"},
        {"key": "consequence", "label": "Consequence"},
        {"key": "url", "label": "Url"},
        {"key": "published_at", "label": "Published"},
        {
            "key": "photo",
            "label": "Photo",
            "format": "image",
            "images": [{"key": "media_" + "1" * 32}],
        },
    ]
    shown, hidden = "art_" + "1" * 32, "art_" + "2" * 32
    base = {"outlet": "Daily Post", "consequence": "It matters.", "url": "https://example.org/a"}
    block["rows"] = [
        {**base, "size": "hero", "title": "Top story", "photo": shown, "published_at": "08:15"},
        {**base, "size": "large", "title": "Second story", "photo": hidden},
        {**base, "size": "large", "title": "Third story", "photo": shown},
        {**base, "size": "compact", "title": "Quick note", "photo": None, "url": "javascript:x"},
        {**base, "size": "compact", "title": "Pictured note", "photo": shown},
        {**base, "size": "weird", "title": "Unknown size", "photo": None},
    ]
    return {**block, **changes}


def test_sized_news_prints_one_story_per_row_with_its_size_class() -> None:
    page = _render(_news())
    stories = page.select("div.news-stories > article.story")
    by_title = {story.h3.get_text(): story for story in stories}

    assert [story.h3.get_text() for story in stories] == [
        "Top story",
        "Second story",
        "Third story",
        "Quick note",
        "Pictured note",
        "Unknown size",
    ]
    assert "lead" in by_title["Top story"]["class"]
    assert "secondary" in by_title["Second story"]["class"]
    assert "row" in by_title["Quick note"]["class"] and "row" in by_title["Pictured note"]["class"]
    assert "secondary" in by_title["Unknown size"]["class"]
    # Images only for refs the manifest declares; the other row prints no image at all.
    assert by_title["Top story"].img["src"] == PIXEL
    assert by_title["Second story"].img is None
    assert by_title["Third story"].img["src"] == PIXEL
    assert by_title["Pictured note"].img["src"] == PIXEL
    assert by_title["Pictured note"].select_one(".story-initial") is None
    # A compact row without an image shows the outlet's initial and no consequence line.
    assert by_title["Quick note"].select_one(".story-initial").get_text() == "D"
    assert by_title["Quick note"].p is None
    assert by_title["Top story"].p.get_text() == "It matters."
    assert by_title["Top story"].small.get_text() == "Daily Post \u00b7 08:15"
    # Only http(s) URLs link the title.
    assert by_title["Top story"].h3.a["href"] == "https://example.org/a"
    assert by_title["Quick note"].h3.a is None


def test_news_without_size_column_prints_the_brief_lines_as_before() -> None:
    page = _render(_news(size_column=None))
    assert page.select("article.story, .news-stories") == []
    assert "Top story" in page.get_text()
    # Brief lines print as bare paragraphs, one per row.
    assert [p.get_text() for p in page.select("p")][:2] == [
        "Daily Post \u00b7 Top story \u00b7 It matters.",
        "Daily Post \u00b7 Second story \u00b7 It matters.",
    ]


async def test_sized_news_lays_out_in_a_pdf() -> None:
    row = SimpleNamespace(
        deliverable_id="dlv_news",
        owner_email=None,
        version=1,
        format="rich",
        title="News",
        content="",
        content_hash="c",
        rich_hash="r",
        rich_payload={
            "media_manifest": {
                "media_" + "1" * 32: {"artifact_ref": "art_" + "1" * 32, "mime_type": "image/png"}
            },
            "blocks": [_news()],
        },
    )
    html = render_standalone_html(
        row,
        media_resolver=lambda _reference, _target: ResolvedMedia(src=PIXEL, mime_type="image/png"),
        render_target="pdf",
    )
    pdf = await render_pdf_bytes(html)
    text = " ".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf.content)).pages)

    assert pdf.content.startswith(b"%PDF")
    assert all(title in text for title in ("Top story", "Third story", "Quick note"))


def test_cards_show_cover_title_badge_and_chips_and_only_the_granted_image() -> None:
    page = _render(_garage(layout="cards"))
    cards = page.select("ul.table-cards > li.table-card")

    assert len(cards) == 2 and page.select_one("table") is None
    assert cards[0].select_one(".table-card-cover img")["src"] == PIXEL
    assert cards[1].select_one(".table-card-cover img") is None
    assert "Image unavailable" in cards[1].select_one(".table-card-cover").get_text()
    assert cards[0].select_one(".layout-title").get_text() == "Wagon"
    assert cards[0].select_one(".layout-subtitle").get_text() == "52,000\u00a0km"
    assert "tone-warning" in cards[0].select_one(".table-badge-pill")["class"]
    # The tone is named for assistive technology, never printed as the raw enum.
    assert cards[0].select_one(".table-badge-pill").get_text() == "Due soon Warning"
    assert cards[0].select_one(".table-badge-pill .sr-only")["lang"] == "en"
    assert [dt.get_text() for dt in cards[0].select(".layout-facts dt")] == ["Oil change"]


def test_a_table_with_images_prints_as_a_table_and_ships_phone_cards() -> None:
    page = _render(_garage())

    assert page.select_one(".table-phone-cards > table") is not None
    assert len(page.select(".table-phone-cards > .table-cards-phone li.table-card")) == 2


def test_a_pdf_keeps_the_table_and_embeds_each_image_once() -> None:
    page = _render(_garage(), target="pdf")

    assert page.select_one("table") is not None
    assert page.select(".table-phone-cards, .table-cards") == []
    assert len(page.select("img")) == 1


def test_a_hosted_page_serves_phones_the_cards_even_though_it_embeds_its_media() -> None:
    page = _render(_garage(), target="pdf", hosted=True)

    assert page.select_one(".table-phone-cards > table") is not None
    assert len(page.select(".table-phone-cards > .table-cards-phone li.table-card")) == 2


def test_cards_keep_the_other_columns_and_the_totals() -> None:
    block = _garage(layout="cards")
    block["columns"] = [
        *[
            {**column, "footer": "sum"} if column["key"] == "km" else column
            for column in block["columns"]
        ],
        {"key": "notes", "label": "Notes", "priority": 3},
    ]
    block["rows"][0]["notes"] = "Squeal in rain"
    page = _render(block)

    first = page.select("li.table-card")[0]
    assert "Squeal in rain" in [dd.get_text() for dd in first.select(".layout-facts dd")]
    assert [dd.get_text() for dd in page.select(".layout-totals dd")] == ["Sum: 83,000\u00a0km"]


def test_a_table_with_data_but_no_rows_still_shows_the_data() -> None:
    page = _render(_table(rows=[], data=[{"id": "a", "name": "Wagon", "status": "x", "km": 1}]))

    assert page.select(".empty-state") == []
    assert "Wagon" in page.select_one("table").get_text()


@pytest.mark.parametrize("container", ["grid", "columns", "card_grid", "dashboard"])
def test_a_layout_container_stays_blank_unless_the_author_wrote_empty(container: str) -> None:
    assert _render({"type": container, "children": []}).select(".empty-state") == []

    written = _render({"type": container, "children": [], "empty": {"title": "All clear"}})
    assert written.select_one(".empty-state strong").get_text() == "All clear"


def test_a_table_whose_binding_found_nothing_shows_the_empty_state() -> None:
    """An evaluated binding with no result leaves `rows: null`, which is not an empty list."""

    page = _render({"type": "data_table", "rows": None, "empty": {"title": "No cars yet"}})

    assert page.select_one(".empty-state strong").get_text() == "No cars yet"
    assert page.select("table, dl") == []


def test_an_evaluated_empty_binding_keeps_its_table_for_the_export() -> None:
    from cognis.core.rich_data import evaluated_payload
    from cognis.models.rich_data import BlockData, DeliverableDataResponse

    payload = {
        "blocks": [
            {
                "type": "data_table",
                "row_key": "id",
                # An image column makes the export scan the evaluated rows for photos.
                "columns": [{"key": "id"}, {"key": "photo", "format": "image"}],
                "rows": {"bind": "{{ data.s.rows }}"},
                "empty": {"title": "No cars yet"},
            }
        ]
    }
    response = DeliverableDataResponse(
        deliverable_id="dlv_layouts",
        source_vector={},
        params={},
        blocks={"$.blocks[0]": BlockData(status="empty", fields={"rows": None})},
        evaluated_at="2026-11-14T00:00:00+00:00",
        evaluator_version="test",
    )

    page = _render(evaluated_payload(payload, response)["blocks"][0])

    assert page.select_one(".empty-state strong").get_text() == "No cars yet"


@pytest.mark.parametrize(
    ("layout", "rows"),
    [
        ("cards", [{"name": "Wagon", "detail": "Due soon"}]),
        ("list", [["Wagon", "Due soon"]]),
    ],
)
def test_cards_and_list_rows_infer_columns_like_the_table_does(
    layout: str, rows: list[Any]
) -> None:
    page = _render({"type": "data_table", "layout": layout, "rows": rows})

    assert page.select_one(".layout-title").get_text() == "Wagon"
    assert page.select_one(".layout-subtitle").get_text() == "Due soon"


def test_layout_table_keeps_the_table_alone() -> None:
    page = _render(_garage(layout="table"))

    assert page.select_one("table") is not None
    assert page.select(".table-cards, .table-phone-cards") == []


def test_tables_without_images_do_not_change() -> None:
    page = _render(_table())

    assert page.select(".table-cards, .table-phone-cards, .table-list") == []
    assert [th.get_text() for th in page.select("th")] == ["Id", "Car", "Status", "Odometer"]


def test_list_rows_show_tone_tile_two_lines_and_trailing_value() -> None:
    block = _table(
        layout="list",
        trailing_column="when",
        columns=[
            {"key": "name", "label": "What", "priority": 1},
            {"key": "detail", "label": "Detail", "priority": 1},
            {"key": "when", "label": "When", "priority": 2},
        ],
        rows=[
            {
                "id": "a",
                "name": "Inspection",
                "detail": "Wagon",
                "when": "31 Jan",
                "tone": "warning",
            }
        ],
    )
    row = _render(block).select_one("ul.table-list > li.table-list-row")

    assert "tone-warning" in row.select_one(".layout-tile")["class"]
    assert row.select_one(".layout-tile [role=img]")["aria-label"] == "Warning"
    assert row.select_one(".layout-title").get_text() == "Inspection"
    assert row.select_one(".layout-subtitle").get_text() == "Wagon"
    assert row.select_one(".layout-when").get_text() == "31 Jan"


def test_columns_are_inferred_from_the_first_object_row() -> None:
    page = _render(
        {"type": "data_table", "layout": "cards", "rows": [None, 3, {"name": "Wagon", "note": "x"}]}
    )

    assert [c.select_one(".layout-title").get_text() for c in page.select("li.table-card")] == [
        "Wagon"
    ]
    assert page.select_one(".layout-subtitle").get_text() == "x"


def test_columns_are_inferred_from_the_first_row_the_viewer_keeps() -> None:
    # A list row first: columns by position, so the later object row has no cell for them.
    page = _render({"type": "data_table", "layout": "list", "rows": [["Wagon"], {"name": "Hatch"}]})

    assert [t.get_text() for t in page.select(".layout-title")] == ["Wagon", ""]


@pytest.mark.parametrize("layout", ["cards", "list"])
def test_cards_and_list_with_only_skipped_rows_show_the_empty_state(layout: str) -> None:
    page = _render(
        {"type": "data_table", "layout": layout, "rows": [None, 3], "empty": {"title": "No rows"}}
    )

    assert page.select_one(".empty-state strong").get_text() == "No rows"
    assert page.select("li") == []


def _metric_grid(statuses: list[str], nested: bool = False, **grid: Any) -> dict[str, Any]:
    from cognis.core.rich_data import evaluated_payload
    from cognis.models.rich_data import BlockData, DeliverableDataResponse

    prefix = "$.blocks[0].items[0].blocks[0]" if nested else "$.blocks[0]"
    metrics = [
        {"type": "metric", "label": f"M{index}", "value": {"bind": "{{ data.s.value }}"}}
        for index, _status in enumerate(statuses)
    ]
    response = DeliverableDataResponse(
        deliverable_id="dlv_layouts",
        source_vector={},
        params={},
        blocks={
            f"{prefix}.children[{index}]": BlockData(
                status=status, fields={} if status == "empty" else {"value": index}
            )
            for index, status in enumerate(statuses)
        },
        evaluated_at="2026-11-14T00:00:00+00:00",
        evaluator_version="test",
    )
    grid_block = {"type": "grid", "children": metrics, **grid}
    block = (
        {"type": "tabs", "items": [{"type": "section", "title": "A", "blocks": [grid_block]}]}
        if nested
        else grid_block
    )
    return evaluated_payload({"blocks": [block]}, response)["blocks"][0]


def test_an_all_empty_bound_metric_grid_exports_as_one_empty_state() -> None:
    neutral = _render(_metric_grid(["empty", "empty"]))
    authored = _render(_metric_grid(["empty", "empty"], empty={"title": "No numbers yet"}))

    assert [e.get_text() for e in neutral.select(".empty-state strong")] == ["Nothing here yet"]
    assert [e.get_text() for e in authored.select(".empty-state strong")] == ["No numbers yet"]
    assert "No data for this selection" not in str(neutral) + str(authored)


def test_an_all_empty_metric_grid_inside_tabs_collapses_too() -> None:
    page = _render(_metric_grid(["empty", "empty"], nested=True))

    assert [e.get_text() for e in page.select(".empty-state strong")] == ["Nothing here yet"]
    assert "No data for this selection" not in str(page)


def test_a_metric_grid_with_a_metric_to_show_keeps_its_metrics() -> None:
    page = _render(_metric_grid(["empty", "fresh"]))

    assert page.select(".empty-state") == []
    assert page.get_text().count("No data for this selection") == 1
    assert "M1" in page.get_text()


def test_a_dashboard_shows_populated_items_next_to_an_empty_metrics_list() -> None:
    block = {
        "type": "dashboard",
        "metrics": [],
        "items": [{"label": "Open issues", "value": 3}],
        "empty": {"title": "Nothing yet"},
    }
    page = _render(block)

    assert "Open issues" in page.get_text() and page.select(".empty-state") == []
    nothing = _render({**block, "items": []})
    assert nothing.select_one(".empty-state strong").get_text() == "Nothing yet"


def test_a_list_row_names_its_tone_once() -> None:
    page = _render(
        _table(
            layout="list",
            status_column="status",
            columns=[
                {"key": "name", "label": "What"},
                {"key": "status", "label": "Status"},
            ],
            rows=[{"id": "a", "name": "Inspection", "status": "Due soon", "tone": "warning"}],
        )
    )
    row = page.select_one("li.table-list-row")

    announced = [
        element
        for element in row.find_all(True)
        if element.get("aria-label") == "Warning"
        or ("sr-only" in element.get("class", []) and element.get_text(strip=True) == "Warning")
    ]
    assert len(announced) == 1
    assert row.select_one(".table-badge-pill").get_text() == "Due soon"


def test_chip_columns_need_declared_columns() -> None:
    block = {"type": "data_table", "row_key": "id", "rows": [{"id": "a"}], "chip_columns": ["id"]}

    with pytest.raises(RichPayloadValidationError) as exc:
        _normalize(block)

    assert "chip_columns[0]" in str(exc.value)


def test_empty_table_shows_the_empty_state_not_a_header_row() -> None:
    declared = _render(
        _table(rows=[], empty={"title": "No cars yet", "body": "Add one.", "run": "add_car"})
    )
    neutral = _render(_table(rows=[]))

    assert declared.select_one(".empty-state strong").get_text() == "No cars yet"
    assert "Add a car" in declared.select_one(".empty-state .action-note").get_text()
    assert declared.select_one("table") is None
    assert neutral.select_one(".empty-state strong").get_text() == "Nothing here yet"
    assert neutral.select_one("table") is None


def test_focus_callout_shows_tile_title_line_and_action_note() -> None:
    page = _render(
        {
            "type": "callout",
            "variant": "focus",
            "tone": "warning",
            "title": "Inspection in 7 weeks",
            "content": "Due 31 January.",
            "run": "add_car",
        }
    )
    focus = page.select_one(".card-variant-focus")

    assert "tone-warning" in focus["class"]
    assert focus.select_one(".focus-tile [role=img]")["aria-label"] == "Warning"
    assert "Inspection in 7 weeks" in focus.get_text() and "Due 31 January." in focus.get_text()
    assert "Add a car" in focus.select_one(".action-note").get_text()


KINDS = [
    {"key": "text", "label": "What"},
    {"key": "marker", "label": "Marker"},
    {"key": "kind", "label": "Kind"},
    {"key": "due", "label": "Due"},
    {"key": "by", "label": "Recorded by"},
    {"key": "notes", "label": "Details"},
]
NOTES = "The contract ends on 31 December.\nOffer: 2,400 per year when paid in advance."


def _decide(**changes: Any) -> dict[str, Any]:
    return {
        "type": "data_table",
        "row_key": "id",
        "layout": "list",
        "expandable": True,
        "title": "Decide",
        "icon": "scale",
        "color": "violet",
        "count": True,
        "title_column": "text",
        "status_column": "marker",
        "icon_column": "kind_icon",
        "color_column": "kind_hue",
        "icon_label_column": "kind",
        "columns": KINDS,
        "rows": [
            {
                "id": "a",
                "text": "Renew the hosting contract?",
                "marker": "overdue 3 d",
                "tone": "critical",
                "kind": "Decide",
                "kind_icon": "scale",
                "kind_hue": "violet",
                "due": "11. 12.",
                "by": "riker",
                "notes": NOTES,
            },
            {"id": "b", "text": "Pick the furniture", "kind": "Decide", "kind_icon": "scale"},
        ],
        **changes,
    }


def test_an_expandable_row_prints_its_text_and_opens_on_the_rest() -> None:
    page = _render(_decide())

    first, second = page.select("ul.table-list > li.table-list-expandable")
    assert first.select_one(".layout-row-text").get_text(strip=True).startswith("Renew the hosting")
    assert first.select_one(".table-badge-pill").get_text(strip=True) == "overdue 3 d"
    # The summary is the text and the marker; everything else is inside the disclosure.
    summary = first.select_one("details > summary")
    assert "riker" not in summary.get_text()
    facts = {d.dt.get_text(): d.dd.get_text() for d in first.select(".layout-facts-inline > div")}
    assert facts == {"Kind": "Decide", "Due": "11. 12.", "Recorded by": "riker"}
    assert first.select_one(".layout-prose").get_text() == NOTES
    # An unset value is left out, not shown as a dash.
    assert {d.dt.get_text() for d in second.select(".layout-facts-inline > div")} == {"Kind"}
    assert second.select(".layout-prose") == []


def test_an_expandable_row_names_its_kind_icon_and_hue() -> None:
    tile = _render(_decide()).select_one("li.table-list-expandable .kind-tile")

    assert tile["role"] == "img"
    assert tile["aria-label"] == "Decide"
    assert "--kind-hue: #7c3aed" in tile["style"]
    assert tile.get_text() == "\u2696"


def test_a_pdf_opens_every_expandable_row() -> None:
    printed = _render(_decide(), target="pdf").select("details")
    assert len(printed) == 2 and all(d.has_attr("open") for d in printed)
    shown = _render(_decide()).select("details")
    assert len(shown) == 2 and not any(d.has_attr("open") for d in shown)


def test_a_list_heading_shows_its_icon_and_row_count() -> None:
    heading = _render(_decide()).select_one(".table-heading")

    assert heading.select_one(".kind-tile").get_text() == "\u2696"
    assert heading.find(["h2", "h3", "h4"]).get_text(strip=True) == "Decide"
    assert heading.select_one(".table-count").get_text() == "2"


def test_hide_when_empty_prints_nothing_where_an_empty_list_would_print_its_state() -> None:
    empty = {"rows": [], "empty": {"title": "Nothing to decide"}}

    assert "Nothing to decide" in _render(_decide(**empty)).get_text()
    hidden = _render(_decide(hide_when_empty=True, **empty))
    assert "Nothing to decide" not in hidden.get_text()
    assert "Decide" not in hidden.get_text()
    assert hidden.select("section.block-data_table") == []


def test_an_expansion_follows_detail_columns_and_keeps_a_declared_subtitle_and_trailing_value() -> (
    None
):
    page = _render(
        _decide(
            subtitle_column="by",
            trailing_column="due",
            detail_columns=["notes", "due", "by"],
        )
    )

    first = page.select_one("li.table-list-expandable")
    assert first.select_one(".layout-subtitle") is None and first.select_one(".layout-when") is None
    # Named columns only (the kind is left out), in the order detail_columns gives them.
    assert [d.dt.get_text() for d in first.select(".layout-facts-inline > div")] == [
        "Due",
        "Recorded by",
    ]
    assert first.select_one(".layout-prose").get_text() == NOTES


def test_a_list_row_that_is_not_expandable_shows_its_kind_icon() -> None:
    page = _render(_decide(expandable=False))

    tile = page.select_one("li.table-list-row .kind-tile")
    assert (tile["aria-label"], tile.get_text()) == ("Decide", "\u2696")
    assert "--kind-hue: #7c3aed" in tile["style"]
    assert page.select_one("li.table-list-row .layout-tile") is None


def test_a_counted_heading_with_no_rows_says_zero_and_a_hidden_one_has_no_contents_entry() -> None:
    zero = _render(_decide(rows=[], empty={"title": "Nothing"}))
    assert zero.select_one(".table-heading .table-count").get_text() == "0"

    row = SimpleNamespace(
        deliverable_id="dlv_layouts",
        owner_email=None,
        version=1,
        format="rich",
        title="Lists",
        content="",
        content_hash="c",
        rich_hash="r",
        rich_payload={
            "metadata": {"toc": True},
            "blocks": [
                _decide(rows=[], hide_when_empty=True),
                {"type": "markdown", "content": "# Other"},
            ],
        },
    )
    page = BeautifulSoup(render_standalone_html(row), "html.parser")
    contents = [link.get_text(strip=True) for link in page.select(".document-toc a")]
    assert contents and "Decide" not in contents


@pytest.mark.parametrize("icon", [["scale"], {"name": "scale"}, 5])
def test_a_heading_icon_that_is_not_a_name_fails_authoring_not_with_a_type_error(icon: Any) -> None:
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload({"blocks": [_decide(icon=icon)]})


PROSE_LINKS = json.loads((FIXTURE.parent / "prose_links.json").read_text())


@pytest.mark.parametrize("case", PROSE_LINKS, ids=[case["text"][:30] for case in PROSE_LINKS])
def test_links_in_expanded_text_are_found_as_the_shared_cases_say(case: dict[str, Any]) -> None:
    assert [list(part) for part in link_parts(case["text"])] == case["parts"]


def test_an_expanded_row_prints_a_url_in_its_details_as_a_link_and_only_http() -> None:
    notes = "Offer: https://example.org/hosting/offer, or javascript:alert(1) and <b>bold</b> text here."
    row = {"id": "a", "text": "Renew", "kind": "Decide", "notes": notes}
    page = _render(_decide(rows=[row]))

    prose = page.select_one(".layout-prose")
    assert [(a["href"], a.get_text()) for a in prose.select("a")] == [
        ("https://example.org/hosting/offer", "https://example.org/hosting/offer")
    ]
    # Everything else, markup included, stays text.
    assert prose.get_text() == notes and prose.select("b") == []
