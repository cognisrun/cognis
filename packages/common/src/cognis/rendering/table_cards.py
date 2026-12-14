"""Roles of a data_table's columns in its picture-card and list-row presentations.

Mirrored by ``cardPlan`` and ``tableLayout`` in
``ui/src/lib/components/rich/table-cards.ts``; ``tests/fixtures/table_cards.json`` holds
the cases both implementations must agree on.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

MAX_CARD_CHIPS = 3
# A value this long, with whitespace, is a paragraph in an expanded row (as the table's free text).
PROSE_LENGTH = 40


_URL = re.compile(r"https?://[^\s<>\"'`]+")
_OPENER = {")": "(", "]": "[", "}": "{"}


def link_parts(text: str) -> list[tuple[str, str | None]]:
    """Split text into plain runs and http(s) links, as (text, href or None).

    Trailing sentence punctuation stays outside the link, and a closing bracket only
    belongs to it when the link opened one. Mirrored by `linkParts` in table-cards.ts.
    """

    parts: list[tuple[str, str | None]] = []
    position = 0
    for found in _URL.finditer(text):
        url = found.group(0)
        if "\\" in url:
            continue
        while url and (
            url[-1] in ".,;:!?\"'"
            or (url[-1] in _OPENER and url.count(url[-1]) > url.count(_OPENER[url[-1]]))
        ):
            url = url[:-1]
        try:
            parsed = urlsplit(url)
            host, _port = parsed.hostname, parsed.port
        except ValueError:  # an unterminated "[" host or a non-numeric port: not a link
            host = None
        if not host:
            continue
        if found.start() > position:
            parts.append((text[position : found.start()], None))
        parts.append((url, url))
        position = found.start() + len(url)
    if position < len(text):
        parts.append((text[position:], None))
    return parts


def is_prose(text: str) -> bool:
    """Whether an expanded row shows this text as a paragraph rather than a fact chip."""

    return "\n" in text or (len(text) >= PROSE_LENGTH and any(ch.isspace() for ch in text))


@dataclass(frozen=True)
class CardPlan:
    """Which column plays which part. Every field holds a column definition or ``None``."""

    image: Mapping[str, Any] | None = None
    title: Mapping[str, Any] | None = None
    subtitle: Mapping[str, Any] | None = None
    status: Mapping[str, Any] | None = None
    tone_key: str = "tone"
    chips: list[Mapping[str, Any]] = field(default_factory=list)
    trailing: Mapping[str, Any] | None = None
    # List rows: row fields (not columns) holding the kind icon, its hue and its accessible name.
    icon_key: str | None = None
    color_key: str | None = None
    label_key: str | None = None
    expandable: bool = False


def table_layout(block: Mapping[str, Any]) -> str:
    """The author's ``layout`` (``table`` when absent or unknown)."""

    layout = block.get("layout")
    return layout if layout in {"table", "cards", "list"} else "table"


def undeclared_keys(rows: object) -> list[str]:
    """The keys of a table without ``columns``: those of its first object row.

    Null and other non-object rows are skipped, as the viewer's ``tableRows`` drops them
    before ``tableColumns`` reads the first row.
    """

    first = (
        next((row for row in rows if isinstance(row, dict)), None)
        if isinstance(rows, list)
        else None
    )
    return [str(key) for key in first] if first is not None else []


def column_definitions(block: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Declared columns as mappings; a bare string column becomes ``{"key": ...}``.

    A table without ``columns`` gets one column per key of its first object row, or per
    position of a list row, labelled like the table headers.
    """

    columns = block.get("columns")
    if not isinstance(columns, list):
        rows = block.get("rows") or block.get("data")
        # The first row the viewer keeps: object rows by key, list rows by position.
        first = (
            next((row for row in rows if isinstance(row, (dict, list))), None)
            if isinstance(rows, list)
            else None
        )
        keys = (
            undeclared_keys([first])
            if isinstance(first, dict)
            else [str(index) for index in range(len(first))]
            if isinstance(first, list)
            else []
        )
        return [{"key": key, "label": key.replace("_", " ").title()} for key in keys]
    definitions: list[Mapping[str, Any]] = []
    for column in columns:
        if isinstance(column, str):
            key: Any = column
        elif isinstance(column, dict):
            key = column.get("key") or column.get("id") or column.get("label")
        else:
            continue
        if key:
            definitions.append({**(column if isinstance(column, dict) else {}), "key": str(key)})
    return definitions


def has_image_column(block: Mapping[str, Any]) -> bool:
    """Whether the table declares an image column, which makes cards its phone default."""

    return any(column.get("format") == "image" for column in column_definitions(block))


def card_plan(block: Mapping[str, Any], columns: Sequence[Mapping[str, Any]]) -> CardPlan:
    """Assign columns to roles: declared fields first, then column order and priority."""

    prioritized = any(isinstance(column.get("priority"), int) for column in columns)

    def priority(column: Mapping[str, Any]) -> int:
        value = column.get("priority")
        return value if isinstance(value, int) else (3 if prioritized else 1)

    def declared(name: str) -> Mapping[str, Any] | None:
        key = block.get(name)
        return (
            next(
                (
                    column
                    for column in columns
                    if column.get("key") == key and column.get("format") != "image"
                ),
                None,
            )
            if isinstance(key, str)
            else None
        )

    image = next((column for column in columns if column.get("format") == "image"), None)
    status = declared("status_column") or next(
        (
            column
            for column in columns
            if column.get("key") == "status" and column.get("format") != "image"
        ),
        None,
    )
    chip_keys = block.get("chip_columns")
    declared_chips = (
        [
            column
            for key in chip_keys
            for column in columns
            if column.get("key") == key and column.get("format") != "image"
        ][:MAX_CARD_CHIPS]
        if isinstance(chip_keys, list)
        else None
    )
    title, subtitle, trailing = (
        declared("title_column"),
        declared("subtitle_column"),
        declared("trailing_column"),
    )
    list_rows = block.get("layout") == "list"
    expandable = list_rows and block.get("expandable") is True
    if expandable:
        # An expandable row is its text and a marker; every other column, including a declared
        # subtitle, trailing value or chip, is part of the expansion.
        declared_chips = []
        subtitle = trailing = None
    taken: list[Mapping[str, Any] | None] = [
        image,
        status,
        title,
        subtitle,
        trailing,
        *(declared_chips or []),
    ]

    def free(limit: int) -> list[Mapping[str, Any]]:
        return [
            column
            for column in columns
            if not any(column is used for used in taken)
            and column.get("format") != "image"
            and priority(column) <= limit
        ]

    lead = free(1)
    chosen_title = title or (lead.pop(0) if lead else None)
    chosen_subtitle = subtitle or (lead.pop(0) if lead and not expandable else None)
    taken.extend([chosen_title, chosen_subtitle])
    rest = free(2)
    chosen_trailing = trailing or (rest.pop(0) if list_rows and not expandable and rest else None)
    tone_column = block.get("tone_column")

    def row_field(name: str) -> str | None:
        value = block.get(name)
        return value if isinstance(value, str) and value else None

    return CardPlan(
        image=image,
        title=chosen_title,
        subtitle=chosen_subtitle,
        status=status,
        tone_key=tone_column if isinstance(tone_column, str) else "tone",
        chips=declared_chips if declared_chips is not None else rest[:MAX_CARD_CHIPS],
        trailing=chosen_trailing,
        icon_key=row_field("icon_column") if list_rows else None,
        color_key=row_field("color_column") if list_rows else None,
        label_key=row_field("icon_label_column") if list_rows else None,
        expandable=expandable,
    )
