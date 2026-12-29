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


def _planned_payload() -> dict[str, Any]:
    payload = _payload()
    payload["actions"]["plan"] = {
        "label": "Plan",
        "inputs": {
            "id": {"type": "text", "max_length": 64},
            "day": {"type": "text", "max_length": 10},
        },
        "workflow": _workflow("plan"),
    }
    payload["actions"]["move"] = {
        "label": "Move",
        "inputs": {
            "id": {"type": "text", "max_length": 64},
            "rank": {"type": "number", "min": -1e9, "max": 1e9},
        },
        "workflow": _workflow("move"),
    }
    payload["blocks"][0]["columns"] += [
        {"key": "holder", "label": "Has it"},
        {"key": "holder_kind", "label": "Holder kind"},
        {"key": "rank", "label": "Rank"},
    ]
    payload["blocks"][0]["item"].update(
        holder_column="holder",
        holder_kind_column="holder_kind",
        waiting_on_column="sender",
        group={"column": "kind", "header_columns": ["state"]},
        plan={"run": "plan", "inputs": {"id": "id"}, "day_input": "day"},
        order={"run": "move", "inputs": {"id": "id"}, "rank_column": "rank", "rank_input": "rank"},
        bulk=["done", "plan"],
    )
    return payload


def test_an_item_list_declares_holder_plan_order_bulk_and_grouping():
    normalized, _ = normalize_required_rich_payload(_planned_payload())
    item = normalized["blocks"][0]["item"]
    assert item["plan"]["presets"] == ["today", "this_week", "later"]
    assert item["order"]["rank_input"] == "rank"
    assert item["bulk"] == ["done", "plan"]
    assert item["group"] == {"column": "kind", "header_columns": ["state"], "collapsed": False}
    assert item["holder_kind_column"] == "holder_kind"
    # A list without bulk slots stores none, so existing documents keep their bytes.
    plain, _ = normalize_required_rich_payload(_payload())
    assert "bulk" not in plain["blocks"][0]["item"]


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (["item", "bulk"], ["drop"], r"bulk slots \['drop'\] must be declared"),
        (["item", "bulk"], ["done", "done"], "bulk slots must be unique"),
        (["item", "bulk"], ["edit"], "Input should be"),
        (["item", "plan", "day_input"], "missing", "day_input 'missing' must be a text input"),
        (["item", "order", "rank_input"], "id", "rank_input 'id' must be a non-integer number"),
        (["item", "order", "rank_column"], "nope", "must be declared columns"),
        (["item", "group", "column"], "nope", "must be declared columns"),
        (["item", "holder_column"], None, "holder_kind_column needs holder_column"),
    ],
)
def test_invalid_item_framework_declarations_are_refused(path, value, message):
    payload = _planned_payload()
    target = payload["blocks"][0]
    for key in path[:-1]:
        target = target[key]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(payload)


def _movable_payload() -> dict[str, Any]:
    """Lanes by state, owners to hand over to, days to plan for, and a list that takes rows."""
    payload = _planned_payload()
    payload["actions"]["set_state"] = {
        "label": "Move",
        "inputs": {
            "id": {"type": "text", "max_length": 64},
            "state": {"type": "enum", "options": ["open", "doing", "blocked"]},
        },
        "optimistic": {"set": {"state": "doing"}},
        "workflow": _workflow("set_state"),
    }
    payload["actions"]["hand_over"] = {
        "label": "Hand over",
        "inputs": {
            "id": {"type": "text", "max_length": 64},
            "owner": {"type": "text", "max_length": 64},
        },
        "workflow": _workflow("hand_over"),
    }
    payload["actions"]["plan"]["inputs"]["preset"] = {
        "type": "enum",
        "options": ["today", "this_week", "later", "day"],
    }
    item = payload["blocks"][0]["item"]
    item["group"] = {
        "column": "state",
        "move": {
            "run": "set_state",
            "inputs": {"id": "id"},
            "value_input": "state",
            "targets": [{"value": "blocked", "label": "Blocked"}],
        },
    }
    item["plan"].update(preset_input="preset", days=7)
    item["delegate"] = {
        "run": "hand_over",
        "inputs": {"id": "id"},
        "target_input": "owner",
        "targets": [
            {"value": "bob@example.com", "label": "Bob", "kind": "person"},
            {"value": "agent:helper", "label": "Helper", "kind": "agent"},
        ],
    }
    item["receive"] = {
        "run": "set_state",
        "inputs": {"id": "id"},
        "value_input": "state",
        "value": "open",
    }
    return payload


def test_an_item_list_declares_what_a_drop_means():
    normalized, _ = normalize_required_rich_payload(_movable_payload())
    item = normalized["blocks"][0]["item"]
    assert item["group"]["move"] == {
        "run": "set_state",
        "inputs": {"id": "id"},
        "value_input": "state",
        "targets": [{"value": "blocked", "label": "Blocked"}],
    }
    assert item["plan"]["days"] == 7
    assert [target["label"] for target in item["delegate"]["targets"]] == ["Bob", "Helper"]
    assert item["receive"]["value"] == "open"
    # A list that declares no drops stores none of it.
    plain, _ = normalize_required_rich_payload(_planned_payload())
    assert "move" not in plain["blocks"][0]["item"]["group"]
    assert "receive" not in plain["blocks"][0]["item"]


def test_a_board_declares_columns_and_lanes_and_a_list_stores_neither():
    payload = _movable_payload()
    payload["blocks"][0]["item"]["group"].update(layout="columns", lane_column="sender")
    normalized, _ = normalize_required_rich_payload(payload)
    group = normalized["blocks"][0]["item"]["group"]
    assert group["layout"] == "columns"
    assert group["lane_column"] == "sender"
    # The default layout is left out, so stored payloads keep their bytes.
    plain, _ = normalize_required_rich_payload(_movable_payload())
    assert "layout" not in plain["blocks"][0]["item"]["group"]
    assert "lane_column" not in plain["blocks"][0]["item"]["group"]


@pytest.mark.parametrize(
    ("group", "message"),
    [
        ({"lane_column": "sender"}, 'lane_column needs layout "columns"'),
        ({"layout": "columns", "lane_column": "nope"}, "must be declared columns"),
    ],
)
def test_a_board_lane_needs_a_columns_layout_and_a_declared_column(group, message):
    payload = _movable_payload()
    payload["blocks"][0]["item"]["group"].update(group)
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(payload)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda item: item["group"]["move"].update(run="missing"),
            "group move run 'missing' must name a declared action",
        ),
        (
            lambda item: item["group"]["move"]["targets"].append(
                {"value": "done", "label": "Done"}
            ),
            r"must offer the values \['done'\]",
        ),
        (
            lambda item: item["group"]["move"]["targets"].append(
                {"value": "blocked", "label": "Again"}
            ),
            "move target values must be unique",
        ),
        (lambda item: item["delegate"].pop("targets"), "both target_input and targets"),
        (
            lambda item: item["delegate"].update(target_input="state", run="set_state"),
            r"delegate target_input 'state' of 'set_state' must offer the values \['bob@",
        ),
        (lambda item: item["receive"].pop("value"), "both value_input and value"),
        (
            lambda item: item["receive"].update(value="archived"),
            r"must offer the values \['archived'\]",
        ),
        (lambda item: item["plan"].update(days=15), "less than or equal to 14"),
    ],
)
def test_invalid_drop_declarations_are_refused(change, message):
    payload = _movable_payload()
    change(payload["blocks"][0]["item"])
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(payload)


@pytest.mark.parametrize(
    ("state_input", "message"),
    [
        # A move sends one string; an enum of several values or of numbers cannot take it.
        (
            {"type": "enum", "options": ["open", "doing", "blocked"], "multiple": True},
            "'state' of 'set_state' must take a single value",
        ),
        ({"type": "enum", "options": [1, 2]}, r"must offer the values \['1'\]"),
    ],
)
def test_a_move_value_needs_an_input_that_takes_one_string(state_input, message):
    payload = _movable_payload()
    payload["actions"]["set_state"]["inputs"]["state"] = state_input
    payload["blocks"][0]["item"]["group"]["move"]["targets"] = [{"value": "1", "label": "One"}]
    payload["blocks"][0]["item"].pop("receive")
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(payload)


def test_a_plan_sends_its_day_and_preset_to_different_inputs():
    payload = _movable_payload()
    payload["blocks"][0]["item"]["plan"]["preset_input"] = payload["blocks"][0]["item"]["plan"][
        "day_input"
    ]
    with pytest.raises(RichPayloadValidationError, match="preset_input must differ from day_input"):
        normalize_required_rich_payload(payload)


def test_a_specific_day_needs_the_day_preset_in_an_enum_preset_input():
    payload = _movable_payload()
    payload["actions"]["plan"]["inputs"]["preset"]["options"] = ["today", "this_week", "later"]
    with pytest.raises(RichPayloadValidationError, match=r"must offer the values \['day'\]"):
        normalize_required_rich_payload(payload)
    payload["blocks"][0]["item"]["plan"]["days"] = 0
    normalize_required_rich_payload(payload)


def test_a_bulk_slot_cannot_skip_the_confirmation_its_action_asks_for():
    payload = _planned_payload()
    payload["actions"]["done"]["confirm"] = True
    with pytest.raises(RichPayloadValidationError, match="must run an action without confirm"):
        normalize_required_rich_payload(payload)


def test_an_integer_rank_cannot_place_a_row_between_two_others():
    payload = _planned_payload()
    payload["actions"]["move"]["inputs"]["rank"]["integer"] = True
    with pytest.raises(RichPayloadValidationError, match="non-integer number"):
        normalize_required_rich_payload(payload)


def test_a_param_may_be_remembered_per_page():
    payload = _payload()
    payload["params"]["q"] = {"type": "text", "max_length": 40, "scope": "page"}
    normalized, _ = normalize_required_rich_payload(payload)
    assert normalized["params"]["q"]["scope"] == "page"
    # The document scope is the default and is not written out.
    assert "scope" not in normalized["params"]["morning"]
    payload["params"]["q"]["scope"] = "tab"
    with pytest.raises(RichPayloadValidationError):
        normalize_required_rich_payload(payload)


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

    def text_of(block: dict) -> str:
        return render_rich_markdown(
            {"blocks": [block]}, title="T", full_view_link=None, deliverable_id="", fallback_text=""
        )

    items = payload["blocks"][0]
    # Rows given as `data` list the same items.
    as_data = {key: value for key, value in items.items() if key != "rows"}
    assert "Send the budget" in text_of({**as_data, "data": items["rows"]})
    assert "Send the budget" in text_of({**as_data, "rows": None, "data": items["rows"]})
    # A list that found nothing shows its empty state, never its settings.
    empty = text_of({**items, "rows": None, "empty": {"title": "Nothing due"}})
    assert "Nothing due" in empty and "Row key" not in empty
    assert "Row key" not in text_of({**items, "rows": None, "hide_when_empty": True})
    # An unevaluated binding is not an empty result.
    bound = text_of({**items, "rows": {"query": "SELECT 1"}, "empty": {"title": "Nothing due"}})
    assert "Nothing due" not in bound and "SELECT" not in bound and "Row key" not in bound
    # A table that declares no rows at all keeps what it says.
    assert "Written by hand" in text_of(
        {"type": "data_table", "title": "Notes", "content": "Written by hand"}
    )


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


_STEPS_SECTION = {
    "type": "data_table",
    "title": "Steps",
    "row_key": "step",
    "columns": [{"key": "step", "label": "Step"}],
    "rows": {"query": "SELECT step FROM steps WHERE item = $open ORDER BY step"},
}


def _detailed_payload() -> dict[str, Any]:
    """An item list on page `list` whose detail shows sections and opens page `item`."""
    payload = _payload()
    blocks = payload.pop("blocks")
    payload["params"]["open"] = {"type": "text", "max_length": 64, "transient": True}
    payload["data_sources"] = {"steps": {"artifact": "art_" + "a" * 32}}
    blocks[0]["item"]["detail"] = {
        "param": "open",
        "sections": [copy.deepcopy(_STEPS_SECTION)],
        "page": "item",
    }
    payload["pages"] = [
        {"id": "list", "title": "List", "blocks": blocks},
        {"id": "item", "title": "Item", "blocks": [copy.deepcopy(_STEPS_SECTION)]},
    ]
    return payload


def test_an_item_detail_declares_sections_and_a_page_for_its_param():
    normalized, _ = normalize_required_rich_payload(_detailed_payload())
    detail = normalized["pages"][0]["blocks"][0]["item"]["detail"]
    assert detail["param"] == "open"
    assert detail["page"] == "item"
    assert [section["title"] for section in detail["sections"]] == ["Steps"]
    assert detail["sections"][0]["rows"] == {
        "query": "SELECT step FROM steps WHERE item = $open ORDER BY step"
    }


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"param": None}, "sections and page need param"),
        ({"param": "missing"}, "detail param 'missing' must be a declared text param"),
        ({"param": "morning"}, "detail param 'morning' must be a declared text param"),
        ({"page": "nowhere"}, "detail page 'nowhere' must be a declared page"),
        ({"sections": [{"type": "action_history"}]}, "block without row_actions"),
        ({"sections": [{**_STEPS_SECTION, "when": {"param": "open"}}]}, "without row_actions"),
    ],
)
def test_invalid_item_details_are_refused(change, message):
    payload = _detailed_payload()
    detail = payload["pages"][0]["blocks"][0]["item"]["detail"]
    for key, value in change.items():
        if value is None:
            del detail[key]
        else:
            detail[key] = value
    with pytest.raises(RichPayloadValidationError, match=message):
        normalize_required_rich_payload(payload)


async def test_detail_sections_are_evaluated_for_the_open_item(tmp_path):
    from cognis.core.evaluation_runtime import EvaluationRuntime

    payload, _ = normalize_required_rich_payload(_detailed_payload())
    source = tmp_path / "steps.csv"
    source.write_text("item,step\na,1 Draft\nb,1 Ask\nb,2 Send\n", encoding="utf-8")
    runtime = EvaluationRuntime(workers=1, timeout=10)
    try:
        result = await runtime.evaluate(
            {
                "payload": payload,
                "sources": {"steps": {"path": str(source), "format": "csv"}},
                "directory": str(tmp_path),
                "params": {"open": "b"},
                "page": "list",
                "now": "2026-12-16T09:00:00+00:00",
            }
        )
    finally:
        await runtime.close()
    section = result["blocks"]["$.pages[0].blocks[0].item.detail.sections[0]"]
    assert section["fields"]["rows"] == [{"step": "1 Ask"}, {"step": "2 Send"}]
