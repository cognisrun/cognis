"""Contract of a gallery whose items are data rows: large picture cards.

The authored form (``items`` as a list of figure blocks) is unchanged and is not
validated here. In the data form ``items`` is a bind or query returning rows
``image`` (artifact ID or null), ``title`` and optional ``caption``, ``badge`` and
``tone`` and ``regions`` (rectangles highlighted on the picture). ``image_purpose`` grants readers the owner's raster images of that
purpose, exactly like an image column of a ``data_table``. ``fallback_image`` is an
ordinary media declaration, shown on cards whose row has no image.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field, model_validator

from cognis.models.artifact import ARTIFACT_PURPOSE_PATTERN
from cognis.models.rich_data import NAME_PATTERN, Definition
from cognis.models.rich_genealogy import DataField
from cognis.models.rich_live import crop_region

# The status tones of data_table cells and metrics, with the aliases metrics accept.
GALLERY_TONES = ("neutral", "positive", "warning", "critical", "info", "success", "danger")
MAX_GALLERY_ROWS = 1000
_ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")


class GalleryLink(Definition):
    """A tapped card sets a declared param to the row's value of a column."""

    param: str = Field(pattern=NAME_PATTERN)
    value: str = Field(min_length=1, max_length=128)
    page: str | None = Field(default=None, min_length=1, max_length=128)


class GalleryFallbackImage(Definition):
    """The picture a data gallery shows on cards whose row has none.

    Authored with ``ref`` (an image file); publication authorizes it like figure media
    and stores the media manifest ``key`` in its place.
    """

    ref: str | None = Field(default=None, min_length=1, description="Image file ID (art_...).")
    key: str | None = Field(
        default=None, min_length=1, description="Media manifest key; set by publication."
    )
    alt: str | None = Field(default=None, description="Text alternative of the picture.")

    @model_validator(mode="after")
    def check_reference(self) -> GalleryFallbackImage:
        if (self.ref is None) == (self.key is None):
            raise ValueError("fallback_image needs exactly one of ref or key")
        return self


class GalleryQueryBlock(Definition):
    """Responsive grid of large picture cards from data rows."""

    type: Literal["gallery"]
    size: Literal["hero"] | None = Field(
        default=None, description="Use hero for one full-column picture per row, up to 480px tall."
    )
    items: DataField = Field(
        description=(
            "Rows image (art_ id or null), title and optional caption, badge, tone "
            "(neutral, positive, warning, critical, info), regions (list of "
            "[x1, y1, x2, y2] rectangles in percent of the image to highlight)."
        )
    )
    image_purpose: str = Field(
        description=(
            "Artifact purpose of the owner's pictures; grants every reader of the document "
            "those images, as an image column does."
        )
    )
    link: GalleryLink | None = Field(
        default=None,
        description=(
            "Tapping a card sets param (a text param or a single-select enum) to the row's "
            "value column; without link a tap enlarges the picture."
        ),
    )
    fallback_image: GalleryFallbackImage | None = Field(
        default=None,
        description=(
            "Picture ({ref} of an image file, optional alt; authorized like figure media) "
            "shown on cards whose row has no image, instead of the empty picture frame."
        ),
    )
    title: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    empty: str | None = Field(
        default=None,
        min_length=1,
        max_length=240,
        pattern=r"\S",
        description="Text shown when the rows are empty.",
    )
    fallback: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        pattern=r"\S",
        description="Markdown shown in PDF, HTML and Markdown exports.",
    )
    span: int | None = None
    surface: str | None = None

    @model_validator(mode="after")
    def check_purpose(self) -> GalleryQueryBlock:
        if (
            ARTIFACT_PURPOSE_PATTERN.fullmatch(self.image_purpose) is None
            or self.image_purpose == "action_input"
        ):
            raise ValueError("image_purpose must be an artifact purpose other than action_input")
        return self


def validate_rows(block_type: str, fields: dict[str, Any]) -> None:
    """Validate evaluated gallery rows."""
    rows = fields.get("items")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("items must evaluate to rows")
    if len(rows) > MAX_GALLERY_ROWS:
        raise ValueError(f"items must not exceed {MAX_GALLERY_ROWS} rows")
    for row in rows:
        badges = row.get("badges")
        if badges is not None:
            if not isinstance(badges, list) or len(badges) > 8:
                raise ValueError("items.badges must be a list of up to eight statuses")
            for badge in badges:
                if (
                    not isinstance(badge, dict)
                    or not isinstance(badge.get("label"), str)
                    or not badge["label"].strip()
                    or badge.get("tone", "neutral") not in GALLERY_TONES
                ):
                    raise ValueError("each badge needs a label and an optional status tone")
        regions = row.get("regions")
        if regions is not None:
            if not isinstance(regions, list):
                raise ValueError("items.regions must be a list of rectangles or null")
            for region in regions:
                try:
                    crop_region(region)
                except ValueError as exc:
                    raise ValueError(f"items.regions: {exc}") from exc
        image = row.get("image")
        if image is not None and not (isinstance(image, str) and _ARTIFACT_ID.fullmatch(image)):
            raise ValueError("items.image must be an artifact id or null")
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("items.title must be a non-empty string")
        for column in ("caption", "badge"):
            if row.get(column) is not None and not isinstance(row[column], str):
                raise ValueError(f"items.{column} must be a string or null")
        if row.get("tone") is not None and row["tone"] not in GALLERY_TONES:
            raise ValueError("items.tone must be neutral, positive, warning, critical or info")
