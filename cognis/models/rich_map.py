"""Contract for interactive, data-backed maps."""

from __future__ import annotations

import builtins
import math
import re
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from cognis.models.rich_actions import RowActionIcon, TableRowAction
from cognis.models.rich_data import NAME_PATTERN, Definition
from cognis.models.rich_genealogy import DataField, _GenealogyBlock
from cognis.rendering.chart_colors import CHART_HUE_TOKENS

MapIcon = Literal[
    "map-pin",
    "house",
    "baby",
    "heart",
    "cross",
    "church",
    "star",
    "flag",
    "camera",
    "building",
    "tent",
    "plane",
    "car",
    "briefcase",
    "graduation-cap",
]


class MapKind(Definition):
    """Presentation for one point category."""

    label: str = Field(min_length=1, max_length=60)
    color: str | None = Field(default=None, json_schema_extra={"enum": [*CHART_HUE_TOKENS, None]})
    icon: MapIcon | None = None

    @field_validator("color")
    @classmethod
    def check_color(cls, value: str | None) -> str | None:
        if value is not None and value not in CHART_HUE_TOKENS:
            raise ValueError("color must be a chart hue token")
        return value


class MapLink(Definition):
    """A point link sets a declared text parameter from a row column."""

    param: str = Field(pattern=NAME_PATTERN)
    value: str = Field(min_length=1, max_length=128)
    label: str | None = Field(default=None, max_length=60)


class MapPageLink(MapLink):
    """A point link that can also open a page of the document, in one history entry."""

    page: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Page id to open with the param set, like a gallery link.",
    )


class MapRowLink(Definition):
    """Sets a declared param from a row column and optionally opens a page."""

    param: str = Field(pattern=NAME_PATTERN)
    value: str = Field(min_length=1, max_length=128)
    page: str | None = Field(default=None, min_length=1, max_length=128)


class MapPopupField(Definition):
    """One key-value row of the popup: a label and the point column shown beside it."""

    label: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=128, description="Column of the point row.")


class MapPopupList(Definition):
    """The popup's list section: the `point_rows` of the selected point."""

    title: str | None = Field(default=None, min_length=1, max_length=60)
    link: MapRowLink | None = Field(
        default=None, description="What tapping a row does; value is a point_rows column."
    )
    empty: str | None = Field(default=None, min_length=1, max_length=120)


class MapPopupAction(Definition):
    """A popup button: an external `url` column or a param `link`."""

    label: str = Field(min_length=1, max_length=60)
    url: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Point column holding an https:// or http:// address, opened in a new tab.",
    )
    link: MapRowLink | None = Field(default=None, description="value is a point column.")

    @model_validator(mode="after")
    def check_target(self) -> MapPopupAction:
        if (self.url is None) == (self.link is None):
            raise ValueError("a popup action needs exactly one of url and link")
        return self


class MapPopup(Definition):
    """Structured popup of a selected point; every value comes from a named column."""

    subtitle: str | None = Field(
        default=None, min_length=1, max_length=128, description="Point column under the title."
    )
    fields: Annotated[builtins.list[MapPopupField], Field(min_length=1, max_length=12)] | None = (
        None
    )
    list: MapPopupList | None = None
    actions: Annotated[builtins.list[MapPopupAction], Field(min_length=1, max_length=4)] | None = (
        None
    )


class MapAddAction(Definition):
    """Action prefilled from a clicked coordinate."""

    run: str = Field(pattern=NAME_PATTERN)
    label: str | None = Field(default=None, min_length=1, max_length=60)
    icon: RowActionIcon | None = None
    inputs: dict[str, Literal["lat", "lon"]] = Field(min_length=1, max_length=24)


class MapBlock(_GenealogyBlock):
    """Interactive map of document data points."""

    type: Literal["map"]
    points: DataField
    kinds: dict[Annotated[str, Field(min_length=1, max_length=64)], MapKind] | None = Field(
        default=None, max_length=24
    )
    link: MapPageLink | None = None
    select_param: str | None = Field(
        default=None,
        pattern=NAME_PATTERN,
        description=(
            "Declared text or single-select enum param holding the selected point id: a tap "
            "sets it, and a value set elsewhere highlights and centres that point."
        ),
    )
    popup: MapPopup | None = None
    point_rows: DataField | None = Field(
        default=None,
        description=(
            "Rows of popup.list: point (a points id), title and optional subtitle, photo, "
            "photo_crop, plus the columns popup.list.link maps."
        ),
    )
    add_action: MapAddAction | None = None
    move_action: TableRowAction | None = None
    point_actions: Annotated[list[TableRowAction], Field(min_length=1, max_length=8)] | None = None
    cluster: bool = Field(default=True, exclude_if=lambda value: value is True)
    height: int | None = Field(default=None, ge=240, le=2000)
    fill: bool = Field(default=False, exclude_if=lambda value: value is False)

    @model_validator(mode="after")
    def check_map(self) -> MapBlock:
        if self.fill and self.height is not None:
            raise ValueError("use at most one of height and fill")
        if self.add_action and set(self.add_action.inputs.values()) != {"lat", "lon"}:
            raise ValueError("add_action must map lat and lon")
        if self.move_action and not {"id", "lat", "lon"} <= set(self.move_action.inputs.values()):
            raise ValueError("move_action must map id, lat and lon")
        if (self.point_rows is None) != (self.popup is None or self.popup.list is None):
            raise ValueError("point_rows and popup.list go together")
        return self


def map_links(block: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(path suffix, link) of every param link a map block declares."""
    links: list[tuple[str, dict[str, Any]]] = []
    if isinstance(block.get("link"), dict):
        links.append(("link", block["link"]))
    popup: dict[str, Any] = block.get("popup") or {}
    if isinstance(popup.get("list"), dict) and isinstance(popup["list"].get("link"), dict):
        links.append(("popup.list.link", popup["list"]["link"]))
    for index, action in enumerate(popup.get("actions") or []):
        if isinstance(action, dict) and isinstance(action.get("link"), dict):
            links.append((f"popup.actions[{index}].link", action["link"]))
    return links


_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~])")
STATIC_POINT_LIMIT = 100


def _plain(value: str) -> str:
    """One line of data text, escaped so Markdown shows it literally."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", " ".join(value.split()))


def static_point_list(block: dict[str, Any], rows: Any, language: str | None) -> str:
    """Markdown list of a map's points for exports: label and kind only, no other columns.

    Heaviest points come first when rows carry a weight; empty when there is nothing to list.
    """
    if not isinstance(rows, list):
        return ""
    kinds: dict[str, Any] = block.get("kinds") or {}
    points = [row for row in rows if isinstance(row, dict)]
    if any(isinstance(row.get("weight"), int | float) for row in points):
        points.sort(key=lambda row: -(row.get("weight") or 0))
    lines = []
    for row in points[:STATIC_POINT_LIMIT]:
        text = _plain(row["label"]) if isinstance(row.get("label"), str) else ""
        if not text:
            continue
        kind = row.get("kind")
        kind_label = (kinds.get(kind) or {}).get("label", kind) if isinstance(kind, str) else None
        if kind_label:
            text += f" ({_plain(str(kind_label))})"
        lines.append(f"- {text}")
    if len(points) > STATIC_POINT_LIMIT:
        more = len(points) - STATIC_POINT_LIMIT
        lines.append(f"- … {'a dalších' if language == 'cs' else 'and'} {more}")
    return "\n".join(lines)


def validate_rows(block_type: str, fields: dict[str, Any]) -> None:
    """Validate evaluated point rows without removing unlocated points."""
    rows = fields.get("points")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("points must evaluate to rows")
    if len(rows) > 10_000:
        raise ValueError("points must not exceed 10000 rows")
    # Ids are unique as text: actions and params carry them as text, so integer 1 and
    # string "1" would name the same point to a workflow.
    ids: set[str] = set()
    for row in rows:
        key = row.get("id")
        if not ((isinstance(key, str) and 1 <= len(key) <= 256) or type(key) is int):
            raise ValueError("points.id must be a string or integer")
        if type(key) is int and abs(key) > 2**53 - 1:
            raise ValueError(
                "points.id exceeds the JavaScript safe integer range; CAST(id AS VARCHAR)"
            )
        if str(key) in ids:
            raise ValueError("points ids must be unique, also as text")
        ids.add(str(key))
        if "lat" not in row or "lon" not in row:
            raise ValueError("points rows need lat and lon")
        lat, lon = row["lat"], row["lon"]
        if (lat is not None or lon is not None) and not (
            type(lat) in (int, float)
            and type(lon) in (int, float)
            and -90 <= lat <= 90
            and -180 <= lon <= 180
            and math.isfinite(lat)
            and math.isfinite(lon)
        ):
            raise ValueError("points coordinates must both be null or finite lat/lon in range")
        for column in ("label", "kind", "detail"):
            if row.get(column) is not None and not isinstance(row[column], str):
                raise ValueError(f"points.{column} must be a string or null")
        weight = row.get("weight")
        if weight is not None and not (
            type(weight) in (int, float) and math.isfinite(weight) and weight >= 0
        ):
            raise ValueError("points.weight must be a finite number of at least 0 or null")
        photo = row.get("photo")
        if photo is not None and not (
            isinstance(photo, str) and re.fullmatch(r"art_[0-9a-f]{32}", photo)
        ):
            raise ValueError("points.photo must be an artifact id or null")
    if "point_rows" in fields:
        _validate_point_rows(fields["point_rows"])


def _validate_point_rows(rows: Any) -> None:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("point_rows must evaluate to rows")
    if len(rows) > 10_000:
        raise ValueError("point_rows must not exceed 10000 rows")
    for row in rows:
        key = row.get("point")
        if not ((isinstance(key, str) and 1 <= len(key) <= 256) or type(key) is int):
            raise ValueError("point_rows.point must be the string or integer id of a point")
        if not (isinstance(row.get("title"), str) and row["title"].strip()):
            raise ValueError("point_rows rows need a title")
        if row.get("subtitle") is not None and not isinstance(row["subtitle"], str):
            raise ValueError("point_rows.subtitle must be a string or null")
        photo = row.get("photo")
        if photo is not None and not (
            isinstance(photo, str) and re.fullmatch(r"art_[0-9a-f]{32}", photo)
        ):
            raise ValueError("point_rows.photo must be an artifact id or null")
