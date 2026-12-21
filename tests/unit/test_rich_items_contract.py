"""Item lists, optimistic/undo action declarations and the action history block."""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest

from cognis.models.deliverable import RichPayloadValidationError, normalize_required_rich_payload


def _workflow(name: str) -> dict[str, Any]:
    return {"steps": [{"name": name, "type": "run", "prompt": "Record it."}]}


def _payload() -> dict[str, Any]:
    return {
        "timezone": "Europe/Prague",
        "params": {"morning": {"type": "text", "default": "08:30", "max_length": 5}},
        "actions": {
            "done": {
                "label": "Done",
                "inputs": {"id": {"type": "text", "max_length": 64}},
                "optimistic": {"hide": True},
                "undo": {"run": "reopen", "inputs_from": "result", "item_input": "id"},
                "workflow": _workflow("done"),
            },
            "reopen": {
                "label": "Reopen",
                "inputs": {"id": {"type": "text", "max_length": 64}},
                "workflow": _workflow("reopen"),
            },
            "snooze": {
                "label": "Snooze",
                "inputs": {
                    "id": {"type": "text", "max_length": 64},
                    "until": {"type": "datetime"},
                },
                "optimistic": {"set": {"state": "snoozed"}},
                "workflow": _workflow("snooze"),
            },
            "add": {
                "label": "Add",
                "inputs": {
                    "title": {"type": "text", "max_length": 200},
                    "when": {"type": "datetime", "default": "now"},
                },
                "workflow": _workflow("add"),
            },
        },
        "blocks": [
            {
                "type": "data_table",
                "layout": "items",
                "row_key": "id",
                "columns": [
                    {"key": "title", "label": "Item"},
                    {"key": "due", "label": "Due"},
                    {"key": "kind", "label": "Kind"},
                    {"key": "sender", "label": "From"},
                    {"key": "state", "label": "State"},
                ],
                "rows": [
                    {
                        "id": "a",
                        "title": "Send the budget",
                        "due": "2026-12-16T15:00:00+01:00",
                        "kind": "task",
                        "sender": "Jana",
                        "state": "open",
                    }
                ],
                "item": {
                    "title_column": "title",
                    "kind_column": "kind",
                    "due_column": "due",
                    "source": {"label_column": "sender"},
                    "capture": {"run": "add", "text_input": "title", "when_input": "when"},
                    "done": {"run": "done", "inputs": {"id": "id"}},
                    "snooze": {
                        "run": "snooze",
                        "inputs": {"id": "id"},
                        "until_input": "until",
                        "morning": {"param": "morning"},
                    },
                },
            },
            {"type": "action_history", "title": "What I did", "limit": 5},
        ],
    }


def test_item_list_and_history_normalize_with_defaults():
    payload, _ = normalize_required_rich_payload(_payload())
    item = payload["blocks"][0]["item"]
    assert item["snooze"]["presets"] == ["hour", "evening", "morning", "next_week", "pick"]
    assert item["snooze"]["morning"] == {"param": "morning"}
    assert item["snooze"]["evening"] == "19:00"
    assert payload["actions"]["done"]["optimistic"] == {"hide": True}
    assert payload["actions"]["done"]["undo"] == {
        "run": "reopen",
        "inputs_from": "result",
        "item_input": "id",
    }
    assert payload["actions"]["snooze"]["optimistic"] == {"set": {"state": "snoozed"}}
    assert payload["blocks"][1] == {"type": "action_history", "title": "What I did", "limit": 5}


def test_an_item_list_keeps_its_display_limit():
    normalized, _ = normalize_required_rich_payload(_change(["blocks", 0, "item", "limit"], 3))
    assert normalized["blocks"][0]["item"]["limit"] == 3


def _change(path: list[Any], value: Any) -> dict[str, Any]:
    payload = _payload()
    target = payload
    for key in path[:-1]:
        target = target[key]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = copy.deepcopy(value)
    return payload


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (["blocks", 0, "item"], None, 'layout "items" together with an item declaration'),
        (["blocks", 0, "row_key"], None, "row_key"),
        (["blocks", 0, "item", "due_column"], "missing", "must be declared columns"),
        (["blocks", 0, "item", "done", "run"], "nope", "'nope' must name a declared action"),
        (["blocks", 0, "item", "done", "fixed"], ["version"], "must be mapped in inputs"),
        (["blocks", 0, "item", "snooze", "until_input"], "id", "must be a datetime input"),
        (["blocks", 0, "item", "snooze", "morning"], "9:00", "String should match pattern"),
        (["blocks", 0, "item", "snooze", "morning"], {"param": "x"}, "param 'x' must be declared"),
        (["blocks", 0, "item", "snooze", "presets"], ["hour", "hour"], "must be unique"),
        (["blocks", 0, "item", "capture", "text_input"], "when", "text_input must be a text input"),
        (["actions", "done", "undo", "run"], "missing", "undo run must name a declared workflow"),
        (["actions", "done", "undo", "item_input"], "nope", "item_input must name a declared"),
        (["actions", "done", "optimistic"], {"hide": True, "set": {"a": 1}}, "exactly one"),
        (["blocks", 1, "actions"], ["nope"], "action_history action 'nope' must be declared"),
        (["blocks", 1, "limit"], 51, "less than or equal to 50"),
        (["blocks", 0, "item", "limit"], 0, "greater than or equal to 1"),
        (["blocks", 0, "item", "kinds"], {"task": {"label": "T", "icon": "rocket"}}, "icon"),
        (["blocks", 0, "item", "kinds"], {"task": {"label": "T", "hue": "neon"}}, "hue"),
    ],
)
def test_invalid_item_declarations_are_refused(path, value, message):
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(_change(path, value))


def test_an_item_form_fixes_only_values_it_can_send_unchanged():
    payload = _payload()
    payload["actions"]["done"]["inputs"]["archived"] = {"type": "boolean"}
    payload["blocks"][0]["columns"].append({"key": "archived", "label": "Archived"})
    done = payload["blocks"][0]["item"]["done"]
    done["inputs"] = {"id": "id", "archived": "archived"}
    done["fixed"] = ["id"]
    normalized, _ = normalize_required_rich_payload(copy.deepcopy(payload))
    assert normalized["blocks"][0]["item"]["done"]["fixed"] == ["id"]

    done["fixed"] = ["archived"]
    with pytest.raises(RichPayloadValidationError, match="must be a text or number input"):
        normalize_required_rich_payload(payload)


def test_static_export_and_channel_render_items_as_a_plain_list():
    from types import SimpleNamespace

    from cognis.channels.rich_markdown import render_rich_markdown
    from cognis.rendering.deliverables import render_standalone_html

    payload, _ = normalize_required_rich_payload(
        _change(["blocks", 0, "item", "kinds"], {"task": {"label": "To do"}})
    )
    row = SimpleNamespace(
        deliverable_id="dlv_items",
        version=1,
        format="rich",
        title="Items",
        content="",
        content_hash="h",
        rich_hash="r",
        rich_payload=payload,
    )
    html = render_standalone_html(row)
    # Due in the document zone, the declared kind label, the source; no table, no controls.
    assert '<span class="rich-item-title">Send the budget</span>' in html
    assert "To do · <time>2026-12-16 15:00</time> · Jana" in html
    assert "Your recent actions are listed in the live document." in html
    markdown = render_rich_markdown(
        payload, title="Items", full_view_link=None, deliverable_id="dlv_items", fallback_text=""
    )
    assert r"- Send the budget — To do, 2026\-12\-16T15:00:00\+01:00" in markdown


def _czech_export_html() -> str:
    from types import SimpleNamespace

    from cognis.rendering.deliverables import render_standalone_html

    base = _payload()
    items = base["blocks"][0]
    capture_only = {**copy.deepcopy(items), "rows": []}
    titled = {**copy.deepcopy(items), "title": "Kontroly"}
    payload = {
        "timezone": "Europe/Prague",
        "number_format": {"locale": "cs-CZ"},
        "metadata": {"toc": True},
        "params": {
            **base["params"],
            "day": {"type": "date_range", "default": "today", "max_span_days": 1},
            "search": {"type": "text", "default": "", "max_length": 40},
            "agent": {"type": "enum", "multiple": True, "options": ["riker"], "default": []},
        },
        "actions": base["actions"],
        "pages": [
            {
                "id": "checks",
                "title": "Kontroly",
                "blocks": [
                    {"type": "date_range", "param": "day", "title": "Den"},
                    {"type": "search", "param": "search", "title": "Hledat"},
                    {"type": "select", "param": "agent", "title": "Agent"},
                    {"type": "markdown", "content": "Kontroly běží bez LLM."},
                    capture_only,
                    {**copy.deepcopy(items), "rows": [], "item": {"title_column": "title"}},
                    titled,
                    {"type": "action_history", "title": "Co jsem udělal"},
                ],
            },
            {"id": "other", "title": "Jiná stránka", "blocks": [copy.deepcopy(items)]},
        ],
    }
    normalized, _ = normalize_required_rich_payload(payload)
    blocks = normalized["pages"][0]["blocks"]
    blocks[0]["value"] = ["2026-12-16T00:00:00+01:00", "2026-12-17T00:00:00+01:00"]
    blocks[1]["value"] = ""
    blocks[2]["value"] = []
    row = SimpleNamespace(
        deliverable_id="dlv_cs",
        version=1,
        format="rich",
        title="Deník",
        content="",
        content_hash="h",
        rich_hash="r",
        rich_payload=normalized,
    )
    return render_standalone_html(row)


def test_a_czech_export_prints_chosen_values_readably_and_omits_empty_controls():
    html = _czech_export_html()
    # One day is printed as that day; an empty search and an agent filter with nothing chosen are not.
    assert "<p>16. 12. 2026</p>" in html
    assert "2026-12-16T00:00:00" not in html
    assert "<p>[]</p>" not in html
    assert "Hledat" not in html
    assert html.count('class="block block-filter"') == 1


def test_a_czech_export_follows_the_document_language_and_drops_the_capture_empty_state():
    html = _czech_export_html()
    assert "Tvé poslední akce jsou v živém dokumentu." in html
    assert "Your recent actions" not in html
    assert "Nothing here yet" not in html
    # A list without capture says it is empty; the one that is only a capture box leaves no card.
    assert html.count('<div class="empty-state"') == 1
    assert "Zatím tu nic není" in html


def test_a_snapshot_says_what_a_control_chose_and_drops_the_ones_with_nothing_chosen():
    from cognis.core.rich_data import evaluated_payload
    from cognis.models.rich_data import DeliverableDataResponse

    payload = {
        "timezone": "Europe/Prague",
        "number_format": {"locale": "cs-CZ"},
        "blocks": [
            {"type": "date_range", "param": "day", "title": "Den"},
            {"type": "search", "param": "search", "title": "Hledat"},
            {"type": "section", "title": "S", "blocks": [{"type": "select", "param": "agent"}]},
        ],
    }
    response = DeliverableDataResponse(
        deliverable_id="dlv_snapshot",
        source_vector={},
        params={
            "day": ["2026-12-16T00:00:00+01:00", "2026-12-19T00:00:00+01:00"],
            "search": "",
            "agent": [],
        },
        blocks={},
        evaluated_at="2026-12-16T00:00:00+00:00",
        evaluator_version="test",
    )

    snapshot = evaluated_payload(payload, response)["blocks"]

    assert snapshot[0] == {
        "type": "key_value",
        "items": [{"label": "Den", "value": "16. 12. 2026 – 18. 12. 2026"}],
    }
    assert [block["type"] for block in snapshot] == ["key_value", "section"]
    assert snapshot[1]["blocks"] == []


def test_a_page_whose_first_block_repeats_its_title_appears_once_in_the_contents():
    html = _czech_export_html()
    contents = html.split('id="document-toc"', 1)[1].split("</aside>", 1)[0]
    assert contents.count(">Kontroly</a>") == 1
    # The one entry still leads to a heading of the page.
    target = re.search(r'<a href="#([^"]+)">Kontroly</a>', contents).group(1)
    assert f'id="{target}"' in html


def test_a_section_titled_like_its_page_is_listed_unless_it_is_the_pages_first_block():
    from types import SimpleNamespace

    from cognis.rendering.deliverables import render_standalone_html

    section = {"type": "section", "title": "Checks"}

    def entries(blocks: list[dict[str, Any]]) -> int:
        row = SimpleNamespace(
            deliverable_id="dlv_checks",
            version=1,
            format="rich",
            title="Checks",
            content="",
            content_hash="h",
            rich_hash="r",
            rich_payload={
                "metadata": {"toc": True},
                "pages": [{"id": "checks", "title": "Checks", "blocks": blocks}],
            },
        )
        html = render_standalone_html(row)
        return html.split('id="document-toc"', 1)[1].split("</aside>", 1)[0].count(">Checks</a>")

    # The page, then its two later sections: the first section is the page's own heading again.
    assert entries([section, section, section]) == 3
    # A subsection inside a layout is never that repetition.
    assert entries([{"type": "columns", "blocks": [section]}]) == 2


def test_chat_actions_cannot_declare_optimistic_or_undo():
    payload = _payload()
    payload["actions"]["reopen"] = {
        "label": "Ask",
        "chat": "Explain.",
        "optimistic": {"hide": True},
    }
    with pytest.raises(RichPayloadValidationError, match="optimistic and undo need a workflow"):
        normalize_required_rich_payload(payload)
