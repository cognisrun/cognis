"""Tests for streamed JSON tool-call argument accumulation helpers."""

from __future__ import annotations

from cognis.json_stream import (
    REPLACE_ARGUMENTS,
    join_tool_call_arguments,
    merge_json_snapshot,
    recover_trailing_json_object,
)


def _delta(arguments: str, *, replace: bool = False) -> dict[str, object]:
    delta: dict[str, object] = {"index": 0, "function": {"arguments": arguments}}
    if replace:
        delta[REPLACE_ARGUMENTS] = True
    return delta


def test_pieces_are_appended_exactly() -> None:
    pieces = ['{"', '{"', ':1, "c": "cancel', 'led", "e": {}', "}"]
    text = ""
    for piece in pieces:
        text = join_tool_call_arguments(text, _delta(piece))
    assert text == '{"{":1, "c": "cancelled", "e": {}}'


def test_a_marked_delta_replaces_the_text() -> None:
    text = join_tool_call_arguments('{"filters":', _delta('{"query":"foo"}', replace=True))
    assert text == '{"query":"foo"}'


def test_a_delta_without_arguments_keeps_the_text() -> None:
    assert join_tool_call_arguments('{"a"', {"index": 0, "function": {"name": "bash"}}) == '{"a"'


def test_snapshot_equal_to_the_text_changes_nothing() -> None:
    result = merge_json_snapshot('{"a": 1}', '{"a": 1}')
    assert (result.merged, result.emitted, result.replaced) == ('{"a": 1}', "", False)


def test_snapshot_that_extends_the_text_adds_its_suffix() -> None:
    result = merge_json_snapshot('{"a": 1', '{"a": 1, "b": 2}')
    assert (result.merged, result.emitted, result.replaced) == (
        '{"a": 1, "b": 2}',
        ', "b": 2}',
        False,
    )


def test_any_other_snapshot_replaces_the_text() -> None:
    result = merge_json_snapshot('{"a": 1, "b": 2}', '{"a": 1}')
    assert (result.merged, result.emitted, result.replaced) == ('{"a": 1}', '{"a": 1}', True)


def test_recover_trailing_json_object_prefers_last_complete_object() -> None:
    raw = '{"broken": tru} {"action": "write_deliverable", "content": "ok"}'
    recovered = recover_trailing_json_object(raw)
    assert recovered == {"action": "write_deliverable", "content": "ok"}
