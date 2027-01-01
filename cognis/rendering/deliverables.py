"""Standalone deliverable HTML/PDF rendering."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote, unquote_to_bytes, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import markdown  # type: ignore[import-untyped]
from bs4 import BeautifulSoup, Comment, Tag
from bs4.element import PageElement
from markdown.inlinepatterns import InlineProcessor  # type: ignore[import-untyped]

from cognis import json_codec as json
from cognis.core.svg_sanitizer import sanitize_svg
from cognis.rendering import rich_math
from cognis.rendering.chart_colors import SERIES_COLORS_KEY, STATIC_HUE_COLORS, SeriesColor
from cognis.rendering.control_values import control_value_text
from cognis.rendering.rich_pages import (
    LIVE_BLOCK_STATIC_NOTES,
    is_query_gallery,
    live_block_static_note,
    section_link_href,
)
from cognis.rendering.rich_quiz import quiz_answer, quiz_lines
from cognis.rendering.rich_step_timer import describe_step_timer
from cognis.rendering.rich_video import parse_video_source, video_empty_note, video_link_label
from cognis.rendering.rich_visuals import (
    DEFAULT_CHART_WIDTH,
    ITEM_PRIORITY_BARS,
    RICH_ICON_SYMBOLS,
    MediaResolver,
    RenderTarget,
    ResolvedMedia,
    chart_rows,
    document_series_colors,
    icon_symbol,
    media_reference,
    metric_sparkline,
    normalize_chart,
    product_criterion_text,
    product_price_text,
    render_chart_svg,
    render_metric_sparkline_svg,
)
from cognis.rendering.table_cards import (
    card_plan,
    column_definitions,
    has_image_column,
    is_prose,
    link_parts,
    undeclared_keys,
)
from cognis.rendering.value_format import (
    TONE_ALIASES,
    NumberFormat,
    format_column_value,
    format_metric_value_parts,
    metric_delta,
    metric_unit_spec,
    resolve_number_format,
    table_footer,
    tone_label,
)
from cognis.ui_assets import resolve_standalone_manifest, standalone_asset_url

RENDERER_VERSION = "standalone-deliverable-v53"
HTML_CACHE_FILENAME = "render.html"
PDF_CACHE_FILENAME = "render.pdf"
PDF_INPUT_MAX_BYTES = 20 * 1024 * 1024
# The deadline includes waiting for a render slot. A 6-page dashboard with 60 blocks
# per page took 37-60 s in WeasyPrint on a loaded host; the two real 6-page
# dashboards it was sized for took 7-15 s.
PDF_RENDER_TIMEOUT_SECONDS = 90.0
# Each render is a child process with its own address-space ceiling.
_PDF_RENDER_SLOT = asyncio.Semaphore(2)
_PDF_DIAGRAM_SEMAPHORE = asyncio.Semaphore(2)

_ALLOWED_TAGS = {
    "a",
    "abbr",
    "aside",
    "b",
    "blockquote",
    "br",
    "caption",
    "code",
    "col",
    "colgroup",
    "dd",
    "del",
    "details",
    "div",
    "dl",
    "dt",
    "em",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "img",
    "ins",
    "kbd",
    "li",
    "mark",
    "ol",
    "p",
    "pre",
    "progress",
    "q",
    "s",
    "section",
    "small",
    "span",
    "strong",
    "sub",
    "summary",
    "sup",
    "svg",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}
_ALLOWED_ATTRS = {
    "a": {"href", "title"},
    "abbr": {"title"},
    "img": {"alt", "src", "title"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
    "svg": {"viewbox", "role", "aria-label"},
    "progress": {"value", "max", "aria-label"},
    "*": {"class"},
}
MARKDOWN_INLINE_HTML_TAGS = (
    "small",
    "sub",
    "sup",
    "kbd",
    "mark",
    "abbr",
    "ins",
    "del",
    "s",
    "u",
    "br",
)
"""Raw HTML tags that render in Markdown; keep in sync with ui/src/lib/markdown.ts."""
_HTML_ATTRIBUTES_RE = r"(?:\s(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)?/?>"
_INLINE_HTML_TAG_RE = (
    r"(?i)</(" + "|".join(tag for tag in MARKDOWN_INLINE_HTML_TAGS if tag != "br") + r")\s*>"
    r"|<(" + "|".join(MARKDOWN_INLINE_HTML_TAGS) + r")" + _HTML_ATTRIBUTES_RE
)
_RAW_HTML_TEXT_RE = (
    r"(?i)<!--.*?-->|</?(?!(?:"
    + "|".join(MARKDOWN_INLINE_HTML_TAGS)
    + r")[\s/>])[a-z][a-z0-9-]*"
    + _HTML_ATTRIBUTES_RE
)
_ALLOWED_HREF_PROTOCOLS = ("http://", "https://", "mailto:", "tel:", "#")
_ALLOWED_SRC_PROTOCOLS = ("data:image/",)

_EMOJI_TEXT_SELECTOR = 0xFE0E
_EMOJI_SELECTOR = 0xFE0F
_EMOJI_ZWJ = 0x200D
_EMOJI_KEYCAP = 0x20E3
_EMOJI_CANCEL_TAG = 0xE007F
_EMOJI_FONT_PATH = Path(__file__).parent / "assets" / "noto-emoji" / "NotoColorEmoji.ttf"


class DeliverableRenderError(RuntimeError):
    """Client-safe deliverable render failure."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class RenderedPdf:
    content: bytes


@dataclass(frozen=True)
class HeadingEntry:
    anchor: str
    title: str
    level: int


def _slug(value: str, *, fallback: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-") or fallback


_MARKDOWN_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")


def _markdown_headings(value: str) -> list[tuple[int, str]]:
    """Extract `#`/`##`/`###`/`####` headings, skipping fenced code blocks.

    Mirrors the fence-tracking in the web renderer's
    `extractMarkdownHeadings` (ui/src/lib/markdown.ts) so a `#` line inside
    a ``` fenced code sample is never miscounted as a real heading by
    either renderer -- this matters here because the heading count feeds a
    TOC-enablement threshold (see `_wrapped_standalone_rich_payload` in
    cognis/api/routes/deliverables.py), and a code sample with a shell
    comment or Python `#` line could otherwise flip that threshold
    differently between the two renderers for the same content.
    """

    headings: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_length = 0
    for line in value.splitlines():
        fence_match = _MARKDOWN_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            char, length = marker[0], len(marker)
            if not in_fence:
                in_fence, fence_char, fence_length = True, char, length
            elif char == fence_char and length >= fence_length:
                in_fence, fence_char, fence_length = False, "", 0
            continue
        if in_fence:
            continue
        heading_match = _MARKDOWN_HEADING_RE.match(line)
        if heading_match and heading_match.group(2).strip():
            headings.append((len(heading_match.group(1)), heading_match.group(2).strip()))
    return headings


_RESERVED_ID_PREFIXES = (
    "rich-section-",
    "cite-",
    "citation-",
    "rich-citation-",
    "reference-",
    "toc-",
    "figure-",
    "table-",
    "mermaid-",
)
_RESERVED_IDS = {"references-heading", "toc"}


class DocumentIdAllocator:
    """Allocate one collision-free HTML/PDF destination namespace."""

    def __init__(self) -> None:
        self._used: set[str] = set()

    def user(self, value: str, *, fallback: str = "section") -> str:
        base = _slug(value, fallback=fallback)
        if base in _RESERVED_IDS or base.startswith(_RESERVED_ID_PREFIXES):
            base = f"section-{base}"
        return self._allocate(base)

    def generated(self, value: str) -> str:
        return self._allocate(_slug(value, fallback="generated"))

    def _allocate(self, base: str) -> str:
        candidate = base
        suffix = 2
        while candidate in self._used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        self._used.add(candidate)
        return candidate


_METRIC_TONES = frozenset({"positive", "warning", "critical", "info"})
# Lucide shapes, the same icons the web viewer shows: the shape tells tones apart without colour.
_TONE_ICONS = {
    "positive": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "warning": (
        '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
        '<path d="M12 9v4"/><path d="M12 17h.01"/>'
    ),
    "critical": (
        '<path d="M12 16h.01"/><path d="M12 8v4"/><path d="M15.312 2a2 2 0 0 1 1.414.586l4.688 '
        "4.688A2 2 0 0 1 22 8.688v6.624a2 2 0 0 1-.586 1.414l-4.688 4.688a2 2 0 0 1-1.414.586H8.688"
        "a2 2 0 0 1-1.414-.586l-4.688-4.688A2 2 0 0 1 2 15.312V8.688a2 2 0 0 1 .586-1.414l4.688-4.688"
        'A2 2 0 0 1 8.688 2z"/>'
    ),
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
}
# Light-theme tone colours as SVG presentation attributes: WeasyPrint resolves neither
# inherited currentColor nor document CSS inside inline SVG. Screen CSS overrides them.
_TONE_STROKES = {
    "positive": "#087f5b",
    "warning": "#b45309",
    "critical": "#b42318",
    "info": "#174f7a",
}
# The print typeface (see the @media print :root rule), set on chart SVGs for the same reason.
# Unquoted: WeasyPrint's SVG attribute parser ignores quoted family names.
_PRINT_FONT_FAMILY = "Archivo Print, DejaVu Sans, sans-serif"


def _document_locale(context: PublicationContext | None) -> str:
    return resolve_number_format(context.number_format if context else None).locale


def _html_lang(rich_payload: object) -> str:
    """Document language from the document ``number_format`` locale, so readers and
    screen readers pronounce localized labels in the right language."""

    layer = rich_payload.get("number_format") if isinstance(rich_payload, dict) else None
    return html.escape(resolve_number_format(layer).locale.split("-")[0].lower(), quote=True)


_EXTERNAL_LINK = re.compile(
    r'(<a\b(?=[^>]*\bhref="(?:https?:|mailto:|tel:))[^>]*>)((?:(?!</a>).)*?)(</a>)',
    re.DOTALL | re.IGNORECASE,
)
_EXTERNAL_LINK_LABELS = {"cs": "(otevře externí web)"}
_EXTERNAL_LINK_ICON = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
    '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>'
)


def _mark_external_links(markup: str, lang: str) -> str:
    """Add the external-link icon after the text of every absolute link.

    A static document has no Cognis origin, so every absolute http(s), mailto and tel link
    leaves it; relative and fragment links stay unmarked. Image-only links get no icon.
    The viewer's `external-link.ts` applies the same rule with the real origin.
    """

    label = _EXTERNAL_LINK_LABELS.get(lang, "(opens external site)")
    mark = f'<span class="external-link-mark" role="img" aria-label="{label}">{_EXTERNAL_LINK_ICON}</span>'

    def add(match: re.Match[str]) -> str:
        opening, inner, closing = match.groups()
        if not re.sub(r"<[^>]*>", "", inner).strip():
            return match.group(0)
        return f"{opening}{inner}{mark}{closing}"

    return _EXTERNAL_LINK.sub(add, markup)


def _tone_marker(tone: str, locale: str) -> str:
    """Icon and accessible name for a status tone; never the raw enum as visible text."""

    canonical = TONE_ALIASES.get(tone, tone)
    named = tone_label(canonical, locale)
    icon = _TONE_ICONS.get(canonical)
    if named is None or icon is None:
        return ""
    language, label = named
    name = html.escape(label, quote=True)
    return (
        f'<span class="tone-marker" data-tone="{canonical}" role="img" lang="{language}" '
        f'aria-label="{name}" title="{name}">'
        '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="none" '
        f'stroke="{_TONE_STROKES[canonical]}" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round">{icon}</svg></span>'
    )


class PublicationContext:
    """Deterministic document-wide navigation, numbering, and citation state."""

    def __init__(
        self,
        payload: dict[str, Any],
        *,
        media_resolver: MediaResolver | None = None,
        render_target: RenderTarget = "html",
        phone_cards: bool | None = None,
    ) -> None:
        metadata = payload.get("metadata")
        self.metadata = metadata if isinstance(metadata, dict) else {}
        self.language = payload.get("language")
        self.quiz_questions: list[dict[str, Any]] = []
        self.math_page = rich_math.EMPTY
        self.presentation = _class_token(
            payload.get("type", self.metadata.get("presentation")), fallback="default"
        )
        from cognis.rendering.rich_pages import rich_export_blocks

        self.blocks = rich_export_blocks(payload)
        self.assets = _object_list(payload.get("assets"))
        manifest = payload.get("media_manifest")
        self.media_manifest: dict[str, Any] = manifest if isinstance(manifest, dict) else {}
        # Embedded raster images a document repeats (a source's icon on every row): the
        # first use defines a class with the image, later uses only name it.
        self.repeated_media: dict[str, str] = {}
        actions = payload.get("actions")
        self.actions: dict[str, Any] = actions if isinstance(actions, dict) else {}
        number_format = payload.get("number_format")
        self.number_format: dict[str, Any] = (
            number_format if isinstance(number_format, dict) else {}
        )
        timezone = payload.get("timezone")
        self.timezone = timezone if isinstance(timezone, str) and timezone else "UTC"
        # An evaluated copy carries the live view's map; a static document derives it.
        evaluated_colors = payload.get(SERIES_COLORS_KEY)
        self.series_colors: dict[str, SeriesColor] = (
            evaluated_colors
            if isinstance(evaluated_colors, dict)
            else document_series_colors(payload)
        )
        self.media_resolver = media_resolver
        self.render_target = render_target
        # Whether an image table also ships its phone cards. A PDF is never a phone (its images
        # are embedded once); a hosted page that embeds media serves phones too.
        self.phone_cards = render_target != "pdf" if phone_cards is None else phone_cards
        # CSS pixel width of the block being rendered; containers narrow it per child.
        self.block_width = (
            PRINT_CONTENT_WIDTH - _PULSE_PAGE_INSET
            if self.presentation == "pulse"
            else PRINT_CONTENT_WIDTH
        )
        self.heading_ids: dict[int, str] = {}
        self.headings: list[HeadingEntry] = []
        self.markdown_headings: dict[int, list[tuple[int, HeadingEntry]]] = {}
        self.ids = DocumentIdAllocator()
        self.references_heading_id = self.ids.generated("references-heading")
        self.figure_numbers: dict[int, int] = {}
        self.table_numbers: dict[int, int] = {}
        self.sources = _deduplicate_sources(_object_list(payload.get("sources")))
        self.source_by_identity = {_source_identity(source): source for source in self.sources}
        self.citation_numbers: dict[str, int] = {}
        self.citation_backrefs: dict[str, list[str]] = {}
        self.citation_ids: dict[tuple[int, str], str] = {}
        self.reference_ids: dict[str, str] = {}
        self.toc_depth = _toc_depth(self.metadata)
        self.number_figures = _numbering_enabled(self.metadata, "figures")
        self.number_tables = _numbering_enabled(self.metadata, "tables")
        self.page_heading: HeadingEntry | None = None
        self._index_blocks(self.blocks)
        self._prepare_citations(self.blocks, self.sources)

    def _index_blocks(self, blocks: list[dict[str, Any]], *, level: int = 2) -> None:
        # Untitled Markdown blocks form one outline at this structural level.
        markdown_base = min(
            (
                source_level
                for block in blocks
                if block.get("type") == "markdown" and not _block_title(block)
                for source_level, _ in _markdown_headings(_block_content(block))
            ),
            default=1,
        )
        for block in blocks:
            title = _navigation_title(block)
            block_type = str(block.get("type") or "")
            markdown_headings = (
                _markdown_headings(_block_content(block)) if block_type == "markdown" else []
            )
            heading_level = (
                min(4, level + markdown_headings[0][0] - markdown_base)
                if markdown_headings and not _block_title(block)
                else level
            )
            hidden_when_empty = block_type == "data_table" and _data_table_is_hidden(block)
            if title and block_type not in _NOT_SECTIONS and not hidden_when_empty:
                anchor = self.ids.user(
                    _text(block, "id") or _text(block, "anchor") or title,
                    fallback="section",
                )
                self.heading_ids[id(block)] = anchor
                # A page's first block often repeats the page title; the contents list it once.
                repeats_page = (
                    level == 2
                    and self.page_heading is not None
                    and self.headings[-1] is self.page_heading
                    and title == self.page_heading.title
                    and not block.get("page_heading")
                )
                if repeats_page:
                    self.page_heading = None
                else:
                    self.headings.append(
                        HeadingEntry(anchor=anchor, title=title, level=heading_level)
                    )
                    self.page_heading = self.headings[-1] if block.get("page_heading") else None
                if block_type == "markdown":
                    start = 0 if _block_title(block) else 1
                    nested = []
                    for index, (source_level, markdown_title) in enumerate(
                        markdown_headings[start:], start=start
                    ):
                        relative_level = (
                            source_level
                            if _block_title(block)
                            else max(0, source_level - markdown_base)
                        )
                        entry = HeadingEntry(
                            anchor=self.ids.user(markdown_title),
                            title=markdown_title,
                            level=min(4, level + relative_level),
                        )
                        nested.append((index, entry))
                        self.headings.append(entry)
                    self.markdown_headings[id(block)] = nested
            if block_type == "figure" and self.number_figures:
                self.figure_numbers[id(block)] = len(self.figure_numbers) + 1
            if (
                block_type in {"table", "comparison_matrix", "decision_matrix"}
                and self.number_tables
            ):
                self.table_numbers[id(block)] = len(self.table_numbers) + 1
            children = block.get("blocks") or block.get("children")
            if isinstance(children, list):
                self._index_blocks(_object_list(children), level=min(level + 1, 4))

    @property
    def show_toc(self) -> bool:
        if self.presentation == "pulse":
            return False
        override = _toc_override(self.metadata)
        top_level_headings = len([h for h in self.headings if h.level == 2])
        return (
            override
            if override is not None
            else _is_substantial_document(self.blocks, top_level_headings)
        )

    def heading(self, block: dict[str, Any], title: str) -> str:
        if not title:
            return ""
        anchor = self.heading_ids.get(id(block))
        id_attr = f' id="{html.escape(anchor, quote=True)}"' if anchor else ""
        level = self.heading_level(block)
        tabindex = ' tabindex="-1"' if anchor else ""
        return f"<h{level}{id_attr}{tabindex}>{html.escape(title)}</h{level}>"

    def heading_level(self, block: dict[str, Any]) -> int:
        anchor = self.heading_ids.get(id(block))
        return next((entry.level for entry in self.headings if entry.anchor == anchor), 2)

    def _prepare_citations(
        self,
        blocks: list[dict[str, Any]],
        inherited_sources: list[dict[str, Any]],
    ) -> None:
        for block in blocks:
            scoped_sources = _resolve_sources(block.get("sources"), inherited_sources)
            available = scoped_sources or inherited_sources
            block_type = str(block.get("type") or "")
            if block_type == "research_answer":
                self._plan_citation_group(
                    block,
                    _first_present(block, "source_ids", "citations"),
                    available,
                )
                items = _object_list(block.get("paragraphs") or block.get("items"))
            elif block_type in {"evidence_report", "claim_cards"}:
                items = _object_list(block.get("claims") or block.get("items") or block.get("data"))
            elif block_type in {"comparison_matrix", "decision_matrix"}:
                items = _object_list(block.get("rows") or block.get("data"))
            elif block_type in {"card", "callout", "status", "metric"}:
                items = [block]
            else:
                items = []
            for item in items:
                refs = _first_present(item, "source_ids", "citations", "sources")
                self._plan_citation_group(item, refs, available)
            if block_type in {"tabs", "accordion", "modal", "gallery"}:
                item_blocks = _object_list(
                    block.get("items") or block.get("data") or block.get("entries")
                )
                self._prepare_citations(item_blocks, available)
            children = block.get("blocks") or block.get("children")
            self._prepare_citations(_object_list(children), available)

    def _plan_citation_group(
        self,
        token: dict[str, Any],
        refs: object,
        available_sources: list[dict[str, Any]],
    ) -> None:
        seen: set[str] = set()
        for source in _resolve_sources(refs, available_sources):
            identity = _source_identity(source)
            if identity in seen:
                continue
            seen.add(identity)
            canonical = self.source_by_identity.setdefault(identity, source)
            if identity not in self.citation_numbers:
                self.citation_numbers[identity] = len(self.citation_numbers) + 1
                self.reference_ids[identity] = self.ids.generated(
                    f"reference-{self.citation_numbers[identity]}"
                )
            number = self.citation_numbers[identity]
            ref_id = self.ids.generated(
                f"cite-{number}-{len(self.citation_backrefs.get(identity, [])) + 1}"
            )
            self.citation_ids[(id(token), identity)] = ref_id
            self.citation_backrefs.setdefault(identity, []).append(ref_id)
            self.source_by_identity[identity] = canonical

    def cite(
        self,
        refs: object,
        available_sources: list[dict[str, Any]],
        *,
        token: dict[str, Any],
    ) -> str:
        resolved = _resolve_sources(refs, available_sources)
        missing = [
            source
            for source in resolved
            if _source_identity(source) not in self.citation_numbers
            or (id(token), _source_identity(source)) not in self.citation_ids
        ]
        if missing:
            self._plan_citation_group(token, refs, available_sources)
        links: list[str] = []
        seen: set[str] = set()
        for source in resolved:
            identity = _source_identity(source)
            if identity in seen:
                continue
            seen.add(identity)
            canonical = self.source_by_identity.setdefault(identity, source)
            number = self.citation_numbers[identity]
            ref_id = self.citation_ids[(id(token), identity)]
            links.append(
                f'<a class="citation" id="{ref_id}" href="#{self.reference_ids[identity]}" '
                f'aria-label="Reference {number}: {html.escape(_source_title(canonical), quote=True)}">'
                f"[{number}]</a>"
            )
        return f'<span class="citation-links">{"".join(links)}</span>' if links else ""


def deliverable_cache_key(row: Any) -> str:
    """Return the render cache key for a deliverable row."""

    payload = {
        "renderer": RENDERER_VERSION,
        "deliverable_id": getattr(row, "deliverable_id", ""),
        "version": int(getattr(row, "version", 0) or 0),
        "format": str(getattr(row, "format", "") or ""),
        "content_hash": str(getattr(row, "content_hash", "") or ""),
        "rich_hash": str(getattr(row, "rich_hash", "") or ""),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def render_standalone_html(
    row: Any,
    *,
    math_page: rich_math.MathPage = rich_math.EMPTY,
    download_pdf_url: str | None = None,
    media_resolver: MediaResolver | None = None,
    render_target: RenderTarget = "html",
    page_media_resolver: MediaResolver | None = None,
) -> str:
    """Render a deliverable as a static, self-contained, sanitized HTML document.

    `page_media_resolver` resolves the addresses a hosted page publishes in its
    head (favicon, link preview) when the body embeds its media instead.
    """

    title = str(getattr(row, "title", None) or "Deliverable")
    rich_payload = getattr(row, "rich_payload", None)
    metadata_value = rich_payload.get("metadata") if isinstance(rich_payload, dict) else None
    metadata: dict[str, Any] = metadata_value if isinstance(metadata_value, dict) else {}
    presentation = _class_token(
        rich_payload.get("type", metadata.get("presentation"))
        if isinstance(rich_payload, dict)
        else metadata.get("presentation"),
        fallback="default",
    )
    canvas = _class_token(metadata.get("canvas"), fallback="standard")
    from cognis.rendering.rich_pages import rich_export_blocks

    raw_blocks = rich_export_blocks(rich_payload) if isinstance(rich_payload, dict) else None
    density_blocks: list[dict[str, Any]] = (
        [block for block in raw_blocks if isinstance(block, dict)]
        if isinstance(raw_blocks, list)
        else []
    )
    density = _document_density(metadata, density_blocks)
    intro, body, has_toc = _render_document(
        row,
        math_page=math_page,
        media_resolver=media_resolver,
        render_target=render_target,
        phone_cards=render_target != "pdf" or page_media_resolver is not None,
    )
    pdf_link = (
        f'<a class="action" data-download-pdf href="{html.escape(download_pdf_url, quote=True)}" '
        'aria-label="Download PDF" title="Download PDF">'
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m-4-4 4 4 4-4M5 20h14"/></svg></a>'
        if download_pdf_url
        else ""
    )
    toc_control = (
        '<button class="action toc-action" type="button" data-toc-toggle '
        'aria-label="Open table of contents" title="Open table of contents" '
        'aria-expanded="false" aria-controls="document-toc">'
        '<svg viewBox="0 0 24 24" aria-hidden="true">'
        '<path d="M4 6h2m3 0h11M4 12h2m3 0h11M4 18h2m3 0h11"/></svg></button>'
        if has_toc
        else ""
    )
    lang = _html_lang(rich_payload)
    authored_language = rich_payload.get("language") if isinstance(rich_payload, dict) else None
    link_language = authored_language if isinstance(authored_language, str) else lang
    body = _mark_external_links(_substitute_emoji(body), link_language)
    intro = _mark_external_links(_substitute_emoji(intro), link_language)
    stylesheet = _CSS.replace(
        "__EMOJI_FONT_SOURCE__",
        (
            (
                "url('cognis-asset:emoji-font') format('truetype'), "
                if render_target == "pdf"
                else ""
            )
            + f"url({_emoji_font_data_url()}) format('truetype')"
            if 'class="emoji"' in body + intro
            else "local('sans-serif')"
        ),
    )
    if render_target == "pdf":
        stylesheet += _PDF_ICON_CSS
    if render_target == "html":
        for name, filename in (
            ("archivo", "archivo.woff2"),
            ("jetbrains-mono", "jetbrains-mono.woff2"),
        ):
            stylesheet = stylesheet.replace(
                f"cognis-asset:{name}",
                "data:font/woff2;base64,"
                + base64.b64encode(
                    (Path(__file__).parent / "assets" / "publication" / filename).read_bytes()
                ).decode("ascii"),
            )
    icon_links = (
        _static_icon_links(rich_payload, page_media_resolver, "html")
        if page_media_resolver
        else _static_icon_links(rich_payload, media_resolver, render_target)
    )
    payload_meta = rich_payload.get("metadata") if isinstance(rich_payload, dict) else None
    identity = payload_meta.get("viewer_identity") if isinstance(payload_meta, dict) else None
    identity_icon = identity.get("icon") if isinstance(identity, dict) else None
    image_fallback = (
        f'  <script data-cognis-runtime="identity-image-fallback">{_IDENTITY_IMAGE_FALLBACK}</script>\n'
        if isinstance(identity_icon, dict) and isinstance(identity_icon.get("key"), str)
        else ""
    )
    return f"""<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
{icon_links}{image_fallback}  <script data-cognis-runtime="theme-bootstrap">{_STANDALONE_THEME_BOOTSTRAP}</script>
  <style>{stylesheet}{math_page.css}</style>
</head>
<body class="presentation-{presentation}" data-rich-density="{density}" data-rich-canvas="{canvas}">
  <main class="page">
    <article class="document">
      <header class="document-header">
        <div>{intro}</div>
        <nav aria-label="Document actions">{toc_control}{pdf_link}</nav>
      </header>
      {body}
    </article>
  </main>
  <script data-cognis-runtime="interactions">{_STANDALONE_INTERACTIONS}</script>
</body>
</html>"""


# Block renderers the standalone client loads as their own chunks (mirrors LOADERS in
# ui/src/lib/components/rich/specialized-blocks-lazy.ts). The shell preloads the ones a
# document uses so they arrive with the entry script.
_STANDALONE_LAZY_BLOCK_SOURCES = {
    "research_answer": "src/lib/components/rich/blocks/ResearchAnswerBlock.svelte",
    "evidence_report": "src/lib/components/rich/blocks/EvidenceReportBlock.svelte",
    "claim_cards": "src/lib/components/rich/blocks/EvidenceReportBlock.svelte",
    "decision_matrix": "src/lib/components/rich/blocks/DecisionMatrixBlock.svelte",
    "comparison_matrix": "src/lib/components/rich/blocks/DecisionMatrixBlock.svelte",
    "day_agenda": "src/lib/components/rich/blocks/DayAgendaBlock.svelte",
    "incident_timeline": "src/lib/components/rich/blocks/IncidentBlock.svelte",
    "incident_checklist": "src/lib/components/rich/blocks/IncidentBlock.svelte",
    "checklist": "src/lib/components/rich/blocks/IncidentBlock.svelte",
    "source_list": "src/lib/components/rich/blocks/SourceListBlock.svelte",
}


def _lazy_block_types(value: Any, found: set[str], depth: int = 0) -> set[str]:
    """Lazily loaded block types anywhere in a payload, like the client's preload walk."""

    if depth > 64:
        return found
    if isinstance(value, list):
        for item in value:
            _lazy_block_types(item, found, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "type" and isinstance(item, str) and item in _STANDALONE_LAZY_BLOCK_SOURCES:
                found.add(item)
            elif isinstance(item, (dict, list)):
                _lazy_block_types(item, found, depth + 1)
    return found


def render_standalone_shell(
    row: Any,
    *,
    math_page: rich_math.MathPage = rich_math.EMPTY,
    media_base: str,
    standalone_url: str,
    pdf_url: str,
    html_url: str = "",
    markdown_url: str = "",
    rich_payload_override: dict[str, Any] | None = None,
    share_expired: bool = False,
    embedded_document_url: str = "",
    theme_family: str | None = None,
    media_query: str = "",
) -> str:
    """Render a client-mounted standalone shell backed by same-origin assets.

    `rich_payload_override`, when given, is used for the hydrated payload
    instead of `row.rich_payload` -- this is how non-rich (markdown/plain/
    html) deliverables get the same SvelteKit-hydrated RichDeliverable shell
    as rich payloads (see `_try_render_standalone_response` in
    `cognis/api/routes/deliverables.py`), by wrapping their content as a
    single block. The `<noscript>` fallback below still renders from `row`
    directly via the existing `_render_document`/Python renderer dispatch,
    which already handles every format on its own.
    """

    manifest = resolve_standalone_manifest()
    if manifest is None:
        raise DeliverableRenderError("standalone_assets_unavailable")

    title = str(getattr(row, "title", None) or "Deliverable")
    content = str(getattr(row, "content", "") or "")
    rich_payload = (
        rich_payload_override
        if rich_payload_override is not None
        else getattr(row, "rich_payload", None)
    )
    payload = rich_payload if isinstance(rich_payload, dict) else {}
    description = _standalone_description(payload, content)
    from cognis.models.rich_quiz import reader_payload

    inert_payload = html.escape(
        json.dumps(
            {
                "content": content,
                "instanceId": str(getattr(row, "deliverable_id", "") or ""),
                "embeddedDocumentUrl": embedded_document_url,
                "themeFamily": theme_family,
                "payload": reader_payload(payload),
                "title": title,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        quote=False,
    )
    intro, body, _has_toc = _render_document(row, noscript=True, math_page=math_page)
    semantic_fallback = _substitute_emoji(f"{intro}{body}")
    styles = "\n".join(
        f'  <link rel="stylesheet" href="{html.escape(standalone_asset_url(path), quote=True)}">'
        for path in manifest.styles
    )
    script_url = standalone_asset_url(manifest.script)
    preload_scripts: list[str] = []
    preload_styles: list[str] = []
    for source in sorted(
        {_STANDALONE_LAZY_BLOCK_SOURCES[kind] for kind in _lazy_block_types(payload, set())}
    ):
        scripts, chunk_styles = manifest.lazy_chunk_assets(source)
        preload_scripts.extend(path for path in scripts if path not in preload_scripts)
        preload_styles.extend(path for path in chunk_styles if path not in preload_styles)
    # Fetched early but never render-blocking: the client applies a chunk's styles when it
    # imports the chunk, so another page's blocks cannot hold back the page that opens.
    preloads = "".join(
        f'\n  <link rel="preload" as="style" href="{html.escape(standalone_asset_url(path), quote=True)}">'
        for path in preload_styles
    ) + "".join(
        f'\n  <link rel="modulepreload" href="{html.escape(standalone_asset_url(path), quote=True)}">'
        for path in preload_scripts
    )
    return f"""<!doctype html>
<html lang="{_html_lang(payload)}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <meta name="description" content="{html.escape(description, quote=True)}">
  <meta property="og:type" content="article">
  <meta property="og:title" content="{html.escape(title, quote=True)}">
  <meta property="og:description" content="{html.escape(description, quote=True)}">
  <meta property="og:url" content="{html.escape(standalone_url, quote=True)}">
{_standalone_icon_links(payload, media_base, media_query)}{styles}{preloads}
</head>
<body>
  <template id="cognis-deliverable-payload"
    data-share-expired="{"true" if share_expired else "false"}"
    data-media-base="{html.escape(media_base, quote=True)}"
    data-media-query="{html.escape(media_query, quote=True)}"
    data-pdf-url="{html.escape(pdf_url, quote=True)}"
    data-html-url="{html.escape(html_url, quote=True)}"
    data-markdown-url="{html.escape(markdown_url, quote=True)}"
    data-standalone-url="{html.escape(standalone_url, quote=True)}">{inert_payload}</template>
  <div id="cognis-deliverable-root"></div>
  <noscript><style>{math_page.css}</style><main class="cognis-noscript"><article>{semantic_fallback}</article></main></noscript>
  <script type="module" src="{html.escape(script_url, quote=True)}"></script>
</body>
</html>"""


def _standalone_icon_links(payload: dict[str, Any], media_base: str, media_query: str = "") -> str:
    """Favicon (and, for images, link-preview image) for the identity icon."""
    metadata = payload.get("metadata")
    identity = metadata.get("viewer_identity") if isinstance(metadata, dict) else None
    icon = identity.get("icon") if isinstance(identity, dict) else None
    name = icon.get("name") if isinstance(icon, dict) else None
    if isinstance(name, str) and name in RICH_ICON_SYMBOLS:
        # A registered name becomes a generated tile from the fixed symbol table.
        tile = (
            "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
            "<rect width='64' height='64' rx='14' fill='#e8edf5'/>"
            "<text x='32' y='45' font-size='38' text-anchor='middle' fill='#1f3a5f'>"
            f"{RICH_ICON_SYMBOLS[name]}</text></svg>"
        )
        tile_href = html.escape("data:image/svg+xml," + quote(tile), quote=True)
        return (
            f'  <link rel="icon" type="image/svg+xml" href="{tile_href}" '
            'data-testid="deliverable-favicon">\n'
        )
    key = icon.get("key") if isinstance(icon, dict) else None
    manifest = payload.get("media_manifest")
    item = manifest.get(key) if isinstance(manifest, dict) and isinstance(key, str) else None
    if not isinstance(item, dict) or not re.fullmatch(r"media_[0-9a-f]{24}", str(key)):
        return ""
    # Raster icons are served as a downscaled WebP, so only SVG declares its type.
    query = f"&{media_query}" if media_query else ""
    return _icon_link_tags(
        f"{media_base}/{key}?w=160{query}", item.get("mime_type") == "image/svg+xml"
    )


def _static_icon_links(
    payload: object, media_resolver: MediaResolver | None, render_target: RenderTarget
) -> str:
    """Favicon tags for the server-rendered page, resolved like its other media."""
    if not isinstance(payload, dict):
        return ""
    named = _standalone_icon_links(payload, "")
    if "data:image/svg+xml," in named:
        return named
    metadata = payload.get("metadata")
    identity = metadata.get("viewer_identity") if isinstance(metadata, dict) else None
    icon = identity.get("icon") if isinstance(identity, dict) else None
    key = icon.get("key") if isinstance(icon, dict) else None
    # Any target: live-data pages render with the embedding (pdf) resolver, and a
    # PDF renderer ignores head links.
    if media_resolver is None or not isinstance(key, str):
        return ""
    reference = media_reference({"media": {"key": key}}, _object_list(payload.get("assets")))
    resolved = media_resolver(reference, render_target) if reference else None
    source = _safe_resolved_media(resolved)
    if not source or resolved is None:
        return ""
    return _icon_link_tags(source, resolved.mime_type == "image/svg+xml")


def _icon_link_tags(source: str, svg: bool) -> str:
    href = html.escape(source, quote=True)
    kind = ' type="image/svg+xml"' if svg else ""
    links = f'  <link rel="icon"{kind} href="{href}" data-testid="deliverable-favicon">\n'
    if source.startswith("data:"):
        # An embedded export icon has no address a link preview could fetch.
        return links
    return (
        f"{links}"
        f'  <link rel="apple-touch-icon" href="{href}">\n'
        f'  <meta property="og:image" content="{href}">\n'
    )


def _standalone_description(payload: dict[str, Any], content: str) -> str:
    metadata = payload.get("metadata")
    if isinstance(metadata, dict):
        for key in ("description", "subtitle", "summary"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return _truncate_description(value)
    return _truncate_description(content or "Cognis rich deliverable")


def _truncate_description(value: str) -> str:
    normalized = " ".join(value.split())
    return normalized[:197].rstrip() + ("…" if len(normalized) > 197 else "")


async def render_pdf_bytes(html_document: str) -> RenderedPdf:
    """Render PDF bytes from standalone HTML in a bounded child process.

    One deadline covers the diagram slot, diagram rendering, the PDF slot and
    the PDF child itself.
    """

    if len(html_document.encode("utf-8")) > PDF_INPUT_MAX_BYTES:
        raise DeliverableRenderError("render_input_too_large")
    from cognis.rendering.render_worker import RenderWorkerError, render_offload, run_render_worker

    loop = asyncio.get_running_loop()
    deadline = loop.time() + PDF_RENDER_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout_at(deadline):
            if (offload := render_offload()) is not None:
                # A worker draws the diagrams and the PDF under its own deadline; this
                # one ends the wait first.
                content = await offload.render_pdf(
                    html_document, timeout=PDF_RENDER_TIMEOUT_SECONDS + 5.0
                )
            else:
                if "block-mermaid" in html_document:
                    html_document = await _embed_mermaid_in_slot(
                        html_document, time.monotonic() + PDF_RENDER_TIMEOUT_SECONDS
                    )
                encoded = html_document.encode("utf-8")
                if len(encoded) > PDF_INPUT_MAX_BYTES:
                    raise DeliverableRenderError("render_input_too_large")
                try:
                    _, (content,) = await run_render_worker(
                        "pdf", encoded, timeout=deadline - loop.time(), slot=_PDF_RENDER_SLOT
                    )
                except RenderWorkerError as exc:
                    raise DeliverableRenderError(f"pdf_render_failed: {exc.category}") from exc
    except TimeoutError as exc:
        raise DeliverableRenderError("render_timeout") from exc
    except DeliverableRenderError:
        raise
    except Exception as exc:
        raise DeliverableRenderError(f"pdf_render_failed: {exc.__class__.__name__}") from exc
    if not content.startswith(b"%PDF") or len(content) < 100:
        raise DeliverableRenderError("pdf_render_failed: invalid_pdf_output")
    return RenderedPdf(content=content)


async def _embed_mermaid_in_slot(document: str, stop_at: float) -> str:
    """Run diagram rendering in a thread that owns its slot until the thread exits.

    A thread cannot be stopped, so a deadline that expires meanwhile keeps the slot
    until the diagram being drawn finishes: no diagram starts after ``stop_at`` and
    each Mermaid subprocess is killed after 15 s.
    """
    async with _PDF_DIAGRAM_SEMAPHORE:
        work = asyncio.ensure_future(asyncio.to_thread(_embed_pdf_mermaid, document, stop_at))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            while not work.done():
                try:
                    await asyncio.wait({work})
                except asyncio.CancelledError:
                    continue
            if not work.cancelled():
                work.exception()
            raise


def _embed_pdf_mermaid(document: str, stop_at: float | None = None) -> str:
    """Rasterize authored Mermaid before WeasyPrint; retain source on failure.

    No diagram starts once ``time.monotonic()`` passes ``stop_at``.
    """
    if "block-mermaid" not in document:
        return document
    soup = BeautifulSoup(document, "html.parser")
    nodes = soup.select(".block-mermaid > pre")
    for pre in nodes[:3]:
        if stop_at is not None and time.monotonic() >= stop_at:
            break
        source = html.unescape(pre.get_text())
        if not source.strip() or len(source.encode("utf-8")) > 32_768:
            continue
        try:
            png = _render_mermaid_png(source)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 2_000_000:
            continue
        image = soup.new_tag("img")
        image["src"] = f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}"
        section = pre.find_parent("section")
        heading = section.find(["h2", "h3", "h4"]) if section else None
        image["alt"] = "Diagram illustrating " + (
            heading.get_text(" ", strip=True) if heading else "the described flow"
        )
        image["class"] = "pdf-mermaid-image"
        pre.replace_with(image)
    return str(soup)


def _render_mermaid_png(source: str) -> bytes:
    binary = os.environ.get("COGNIS_MERMAID_CLI") or shutil.which("mmdc")
    if not binary:
        raise ValueError("Mermaid CLI unavailable")
    with tempfile.TemporaryDirectory(prefix="cognis-pdf-mermaid-") as directory:
        root = Path(directory)
        source_path = root / "diagram.mmd"
        output_path = root / "diagram.png"
        config_path = root / "puppeteer.json"
        mermaid_config = root / "mermaid.json"
        source_path.write_text(source, encoding="utf-8")
        config_path.write_text(
            '{"args":["--no-sandbox","--disable-setuid-sandbox",'
            '"--disable-dev-shm-usage","--proxy-server=http://127.0.0.1:9",'
            '"--proxy-bypass-list=<-loopback>"]}',
            encoding="utf-8",
        )
        mermaid_config.write_text(
            '{"securityLevel":"strict","secure":["securityLevel","maxTextSize","maxEdges"],'
            '"maxTextSize":32768,"maxEdges":500}',
            encoding="utf-8",
        )
        environment = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": directory,
            "XDG_CONFIG_HOME": directory,
            "PUPPETEER_EXECUTABLE_PATH": os.environ.get(
                "PUPPETEER_EXECUTABLE_PATH", "/usr/bin/chromium"
            ),
            "PUPPETEER_SKIP_DOWNLOAD": "true",
        }
        options: dict[str, Any] = {}
        if os.geteuid() == 0:
            for path in (root, source_path, config_path, mermaid_config):
                os.chown(path, 65534, 65534)
            options.update(user=65534, group=65534)
        process = subprocess.Popen(
            [
                binary,
                "-i",
                str(source_path),
                "-o",
                str(output_path),
                "-p",
                str(config_path),
                "-c",
                str(mermaid_config),
                "-b",
                "white",
                "--size",
                "1200",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=environment,
            start_new_session=True,
            **options,
        )
        try:
            _, stderr = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise ValueError("Mermaid render timed out") from None
        if process.returncode or not output_path.is_file():
            raise ValueError(f"Mermaid render failed: {stderr[-200:].decode(errors='replace')}")
        if output_path.stat().st_size > 2_000_000:
            raise ValueError("Mermaid image too large")
        return output_path.read_bytes()


def _render_pdf_sync(html_document: str) -> bytes:
    from weasyprint import HTML  # type: ignore[import-untyped]
    from weasyprint.text.fonts import FontConfiguration  # type: ignore[import-untyped]

    # The standalone fallback embeds the full font for offline browsers. PDF
    # already resolves these exact bytes locally; avoid parsing 14 MB of CSS URL.
    if "data:font/ttf;base64," in html_document:
        html_document = html_document.replace(_emoji_font_data_url(), "cognis-asset:emoji-font")
    font_config = FontConfiguration()
    return cast(
        bytes,
        HTML(string=html_document, url_fetcher=_RestrictedResourceFetcher()).write_pdf(
            font_config=font_config
        ),
    )


class _RestrictedResourceFetcher:
    """Adapt allowlisted bytes to WeasyPrint's response API (68+)."""

    _fail_on_errors = False

    def __call__(self, url: str) -> Any:
        from weasyprint.urls import URLFetcherResponse  # type: ignore[import-untyped]

        resource = _blocked_url_fetcher(url)
        return URLFetcherResponse(
            url=url,
            body=resource["string"],
            headers={"Content-Type": resource["mime_type"]},
        )


def _blocked_url_fetcher(url: str) -> dict[str, object]:
    publication_fonts = {
        "cognis-asset:archivo": "archivo.woff2",
        "cognis-asset:jetbrains-mono": "jetbrains-mono.woff2",
    }
    if url in publication_fonts:
        return {
            "string": (
                Path(__file__).parent / "assets" / "publication" / publication_fonts[url]
            ).read_bytes(),
            "mime_type": "font/woff2",
        }
    if url == "cognis-asset:emoji-font":
        return {
            "string": _EMOJI_FONT_PATH.read_bytes(),
            "mime_type": "font/ttf",
        }
    font_match = re.match(r"^data:font/ttf;base64,(.+)$", url, re.I | re.S)
    if font_match:
        return {
            "string": base64.b64decode(font_match.group(1), validate=True),
            "mime_type": "font/ttf",
        }
    svg_match = re.fullmatch(r"data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)", url)
    if svg_match:
        # Embedded authorized media; the bytes are sanitized again at this boundary.
        sanitized = sanitize_svg(base64.b64decode(svg_match.group(1), validate=True))
        if sanitized is not None:
            return {"string": sanitized, "mime_type": "image/svg+xml"}
    safe_source = _safe_image_src(url)
    if safe_source and safe_source.lower().startswith("data:image/svg+xml,"):
        return {
            "string": unquote_to_bytes(safe_source.split(",", 1)[1]),
            "mime_type": "image/svg+xml",
        }
    match = re.match(
        r"^data:(image/(?:png|jpeg|gif|webp));base64,(.+)$",
        safe_source,
        re.I | re.S,
    )
    if match:
        return {
            "string": base64.b64decode(match.group(2), validate=True),
            "mime_type": match.group(1).lower(),
        }
    raise ValueError(f"external resource loading is disabled: {url}")


_DENSITY_SIGNAL_TYPES = frozenset(
    {
        "dashboard",
        "status",
        "status_grid",
        "metric",
        "kv",
        "key_value",
        "table",
        "comparison_matrix",
        "decision_matrix",
        "chart",
        "incident_timeline",
        "incident_checklist",
        "checklist",
    }
)


def _document_density(metadata: object, blocks: list[dict[str, Any]]) -> str:
    """Mirror of the web renderer's richDensity() (rich-deliverable.ts):
    a spacing-rhythm heuristic, not an authoring requirement. An explicit
    metadata.density always wins; otherwise a composition dominated by
    dashboard/metric/table/status blocks reads "dense" (tighter rhythm)
    while a composition dominated by prose/research blocks stays "airy"
    (the default, more generous rhythm)."""
    meta = metadata if isinstance(metadata, dict) else {}
    explicit = meta.get("density")
    if explicit in {"compact", "dense"}:
        return "compact"
    if explicit in {"comfortable", "airy"}:
        return "comfortable"
    total = 0
    signals = 0

    def visit(block: dict[str, Any]) -> None:
        nonlocal total, signals
        total += 1
        if str(block.get("type") or "") in _DENSITY_SIGNAL_TYPES:
            signals += 1
        children = (
            block.get("blocks") if isinstance(block.get("blocks"), list) else block.get("children")
        )
        if not isinstance(children, list) and str(block.get("type") or "") in {
            "accordion",
            "gallery",
            "modal",
            "tabs",
        }:
            children = block.get("items")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    visit(child)

    for block in blocks:
        if isinstance(block, dict):
            visit(block)
    if total == 0:
        return "comfortable"
    return "compact" if signals >= 3 and signals / total >= 0.35 else "comfortable"


def _render_document(
    row: Any,
    *,
    math_page: rich_math.MathPage = rich_math.EMPTY,
    noscript: bool = False,
    media_resolver: MediaResolver | None = None,
    render_target: RenderTarget = "html",
    phone_cards: bool | None = None,
) -> tuple[str, str, bool]:
    format_name = str(getattr(row, "format", "") or "markdown").lower()
    content = str(getattr(row, "content", "") or "")
    title = str(getattr(row, "title", None) or "Deliverable")
    if format_name == "rich":
        payload = getattr(row, "rich_payload", None)
        if isinstance(payload, dict):
            from cognis.rendering.rich_pages import rich_export_blocks

            blocks = rich_export_blocks(payload)
            if isinstance(blocks, list) and blocks:
                payload_sources = payload.get("sources")
                sources = (
                    [source for source in payload_sources if isinstance(source, dict)]
                    if isinstance(payload_sources, list)
                    else []
                )
                context = PublicationContext(
                    payload,
                    media_resolver=media_resolver,
                    render_target=render_target,
                    phone_cards=phone_cards,
                )
                context.math_page = math_page
                # The context's own blocks: its heading ids are keyed by block identity.
                valid_blocks = [block for block in context.blocks if isinstance(block, dict)]
                first = valid_blocks[0] if valid_blocks else None
                if first and str(first.get("type") or "") == "hero":
                    intro = _render_intro(
                        first,
                        fallback_title=title,
                        metadata=payload.get("metadata"),
                        context=context,
                    )
                    hero_content = (
                        _markdown_to_html(_block_content(first)) if _block_content(first) else ""
                    )
                    hero_children = hero_content + _render_children(
                        first, sources=sources, context=context
                    )
                    valid_blocks = valid_blocks[1:]
                else:
                    intro = _render_intro(
                        {}, fallback_title=title, metadata=payload.get("metadata"), context=context
                    )
                    hero_children = ""
                body = hero_children + "".join(
                    _render_block(block, sources=sources, context=context) for block in valid_blocks
                )
                toc = _render_toc(context) if context.show_toc else ""
                bibliography = _render_bibliography(context)
                if context.quiz_questions:
                    cs = context.language == "cs"
                    if noscript:
                        note = "Řešení najdete v PDF." if cs else "See the PDF for the answer key."
                        bibliography += f"<p>{note}</p>"
                    else:
                        label = "Řešení" if cs else "Answer key"
                        answers = ""
                        for question in context.quiz_questions:
                            answer = quiz_answer(question, context.language)
                            value = (
                                math_page.prose(answer, context.language)
                                if question.get("math")
                                else html.escape(answer)
                            )
                            answers += f"<li>{value}</li>"
                        bibliography += (
                            '<section style="break-before:page;overflow-wrap:anywhere">'
                            f"<h2>{label}</h2><ol>{answers}</ol></section>"
                        )
                return (
                    intro,
                    f'<div class="document-layout">{toc}'
                    f'<div class="document-content">{body}{bibliography}</div></div>',
                    context.show_toc,
                )
        return _render_intro({}, fallback_title=title), _markdown_to_html(content), False
    if format_name == "html":
        return _render_intro({}, fallback_title=title), sanitize_html(content), False
    if format_name == "plain":
        return _render_intro({}, fallback_title=title), f"<pre>{html.escape(content)}</pre>", False
    body = math_page.prose(content, None, _markdown_to_html)
    return _render_intro({}, fallback_title=title), body, False


def _render_intro(
    block: dict[str, Any],
    *,
    fallback_title: str,
    metadata: object = None,
    context: PublicationContext | None = None,
) -> str:
    meta = metadata if isinstance(metadata, dict) else {}
    title = _block_title(block) or _text(meta, "title") or fallback_title
    subtitle = _text(block, "subtitle") or _text(block, "dek") or _text(meta, "subtitle")
    eyebrow = _text(block, "eyebrow") or _text(meta, "eyebrow")
    badges = block.get("badges") or block.get("tags") or meta.get("badges")
    badge_html = _render_badges(badges)
    viewer_identity_html = _render_viewer_identity(meta.get("viewer_identity"), context)
    subtitle_html = f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ""
    if meta.get("pulse_version") == 3 and meta.get("edition_at"):
        from babel.dates import format_datetime

        stamp = datetime.fromisoformat(meta["edition_at"])
        cs = _document_locale(context).startswith("cs")
        date = format_datetime(
            stamp,
            "EEEE d. MMMM · HH:mm" if cs else "EEEE d MMM · HH:mm",
            locale="cs" if cs else "en",
        )
        subtitle_html = f'<p class="subtitle">{html.escape(date)}</p>' + subtitle_html
    eyebrow_html = f'<p class="eyebrow">{html.escape(eyebrow)}</p>' if eyebrow else ""
    # Only an `aside` image sits in the intro, beside the title; the lead hero has never printed
    # its other placements, and those documents keep their output.
    media = block.get("media")
    aside_html = (
        _render_card_media(block, context=context)
        if isinstance(media, dict) and media.get("placement") == "aside"
        else ""
    )
    return (
        f"{aside_html}{viewer_identity_html}{eyebrow_html}{badge_html}"
        f"<h1>{html.escape(title)}</h1>{subtitle_html}"
    )


def _render_block(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]] | None = None,
    context: PublicationContext | None = None,
) -> str:
    rendered = _render_block_content(block, sources=sources, context=context)
    attributes = _block_presentation_attributes(block)
    if not attributes:
        return rendered
    block_type = html.escape(str(block.get("type") or ""), quote=True)
    return (
        f'<div class="block-presentation block-presentation-{block_type}"{attributes}>'
        f"{rendered}</div>"
    )


def _render_block_content(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]] | None = None,
    context: PublicationContext | None = None,
) -> str:
    available_sources = sources or []
    block_type = str(block.get("type") or "section")
    title = _block_title(block)
    content = _block_content(block)
    child_html = _render_children(block, sources=available_sources, context=context)
    if (
        "empty" in block
        and block_type in {"columns", "grid", "card_grid", "dashboard"}
        and not child_html.strip()
        and not _child_blocks(block)
        and not (block_type == "dashboard" and _render_dashboard_items(block))
    ):
        # A layout container with no content stays blank unless the author wrote `empty`.
        child_html = _render_empty_state(block["empty"], context)
    heading = context.heading(block, title) if context else _heading(title)
    if block_type in {"section", "section_header"}:
        heading = _with_section_link(heading, block.get("link"))
    if block_type == "markdown":
        if context:
            if block.get("math") is not False:
                markdown_html = context.math_page.prose(
                    content,
                    context.language,
                    lambda text: _markdown_with_publication_heading(text, block, context),
                )
            else:
                markdown_html = _markdown_with_publication_heading(content, block, context)
            if not title:
                heading = ""
        else:
            markdown_html = _markdown_to_html(content)
        return f'<section class="block block-{html.escape(block_type)}">{heading}{markdown_html}{child_html}</section>'
    if block_type == "section_header":
        subtitle = _text(block, "subtitle")
        status = _scalar_text(block.get("status"))
        tone = _class_token(block.get("tone"), fallback="neutral")
        return (
            f'<header class="block block-section-header tone-{tone}">'
            f'{_eyebrow(block)}{heading}<p class="subtitle">{html.escape(subtitle)}</p>'
            f"{f'<p class="status-value">Status: {html.escape(status)}</p>' if status else ''}"
            "</header>"
        )
    if block_type == "research_answer":
        return _render_research_answer(
            block, sources=available_sources, child_html=child_html, context=context
        )
    if block_type in {"evidence_report", "claim_cards"}:
        return _render_evidence_report(
            block, sources=available_sources, child_html=child_html, context=context
        )
    if block_type in {"section", "stack", "columns", "grid", "card_grid"}:
        subtitle = _text(block, "subtitle") or _text(block, "description")
        columns_style = (
            _explicit_columns_style(block) if block_type in {"columns", "grid", "card_grid"} else ""
        )
        if context and block_type != "section" and block_type != "stack":
            pulse = context.presentation == "pulse"
            if _print_stacks(block, context.block_width, pulse):
                columns_style += " data-print-stack"
            else:
                tracks = _track_widths(block, context.block_width - _surface_inset(block), pulse)
                columns_style += f' data-print-tracks="{len(tracks)}"'
        preamble = (
            f"{_eyebrow(block)}{heading}"
            f"{f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ''}"
            f"{_markdown_to_html(content)}"
        )
        if preamble and block_type in {"columns", "grid", "card_grid"}:
            # One full-row cell, so title and text never take a chart's grid track.
            preamble = f'<div class="grid-preamble">{preamble}</div>'
        return (
            f'<section class="block block-{html.escape(block_type)}"{columns_style}>'
            f"{preamble}{child_html}</section>"
        )
    if block_type in {"tabs", "accordion", "modal", "gallery"} and not is_query_gallery(block):
        return _render_item_container(
            block,
            block_type=block_type,
            sources=available_sources,
            child_html=child_html,
            context=context,
        )
    if block_type == "action_history":
        note = _localized(
            context,
            "Your recent actions are listed in the live document.",
            "Tvé poslední akce jsou v živém dokumentu.",
        )
        return (
            f'<section class="block block-action-history">{_eyebrow(block)}{heading}'
            f'<p class="action-note">{html.escape(note)}</p></section>'
        )
    if block_type == "proposal":
        return _render_proposal(block, heading=heading, context=context)
    if block_type == "item_filter":
        # A copy has every row; the reader's choices live in the document's viewer.
        note = _localized(
            context,
            "Filters and search work only in the live document.",
            "Filtry a hledání fungují jen v živém dokumentu.",
        )
        return f'<p class="action-note item-filter-note">{html.escape(note)}</p>'
    if block_type == "work_list":
        # Live work is the owner's private state; exports never carry it, and a block that
        # hides when empty prints nothing.
        if block.get("hide_when_empty") is True:
            return ""
        note = _localized(
            context,
            "Live work for this document is listed in the live document.",
            "Rozpracovaná práce tohoto dokumentu je v živém dokumentu.",
        )
        return (
            f'<section class="block block-work-list">{heading}'
            f'<p class="action-note">{html.escape(note)}</p></section>'
        )
    if block_type == "actions":
        definitions = context.actions if context else {}
        names = []
        for item in block.get("items") or []:
            run = item.get("run") if isinstance(item, dict) else None
            definition = definitions.get(run) if isinstance(run, str) else None
            label = _text(item, "label") if isinstance(item, dict) else ""
            if not label and isinstance(definition, dict):
                label = _text(definition, "label")
            if label:
                names.append(f"<li>{html.escape(label)}</li>")
        if not names and block.get("copy_text") is not None:
            return ""  # Only a Copy button: nothing to print.
        return (
            f'<section class="block block-actions">{_eyebrow(block)}{heading}'
            f"{f'<ul class="action-list">{"".join(names)}</ul>' if names else ''}"
            '<p class="action-note">Available in the live document.</p></section>'
        )
    if block_type == "action" and _is_bare_action(block):
        definition = context.actions.get(block["run"]) if context else None
        definition = definition if isinstance(definition, dict) else {}
        label = _text(definition, "label") or block["run"]
        description = _text(definition, "description")
        description_html = (
            f'<p class="action-description">{html.escape(description)}</p>' if description else ""
        )
        return (
            f'<section class="block block-action-option">{description_html}'
            f'<span class="action-pill{"" if definition.get("group") else " primary"}">{html.escape(label)}</span>'
            '<p class="action-note">Available in the live document.</p></section>'
        )
    if block_type in {"card", "callout", "action"}:
        # "action" is a standalone block type with no dedicated visual
        # treatment of its own -- it shares the existing card "action"
        # variant (a compact, accent-bordered call-to-action card). Default
        # the variant only when the author didn't already pick one, and
        # render through the "card" wrapper class so the existing
        # `.block-card.card-variant-action` styling applies.
        if block_type == "action":
            if not isinstance(block.get("variant"), str):
                block = {**block, "variant": "action"}
            wrapper_type = "card"
            if isinstance(block.get("run"), str):
                block, content, child_html = _static_run_action(
                    block, content=content, child_html=child_html, context=context
                )
        else:
            wrapper_type = block_type
        return _render_card(
            block,
            block_type=wrapper_type,
            heading=heading,
            content=content,
            child_html=child_html,
            available_sources=available_sources,
            context=context,
        )
    if block_type in {"dashboard", "status", "status_grid"}:
        description = _text(block, "description") or _text(block, "subtitle")
        status = _scalar_text(block.get("status"))
        status_html = f'<p class="status-value">{html.escape(status)}</p>' if status else ""
        return (
            f'<section class="block block-{html.escape(block_type)}">'
            f"{_eyebrow(block)}{heading}"
            f"{_markdown_to_html(content or description)}{status_html}"
            f"{_render_dashboard_items(block)}"
            f"{f'<div class="dashboard-blocks">{child_html}</div>' if child_html else ''}</section>"
        )
    if block_type == "metric":
        label = _text(block, "label") or title
        unit = _scalar_text(block.get("unit"))
        metric_format = resolve_number_format(
            context.number_format if context else None, block.get("number_format")
        )
        formatted = format_metric_value_parts(block, metric_format)
        value = (
            formatted[0] if formatted is not None else _scalar_text(block.get("value")) or content
        )
        suffix = formatted[1] if formatted is not None else ""
        if metric_unit_spec(block) is not None:
            unit = ""
        # The formatted unit keeps its own space, so the text still reads "1,425 EUR".
        suffix_html = (
            f'<span class="metric-unit joined">{html.escape(suffix)}</span>' if suffix else ""
        )
        tone = _class_token(block.get("tone"), fallback="")
        tone = TONE_ALIASES.get(tone, tone)
        tone_class = f" tone-{tone}" if tone in _METRIC_TONES else ""
        # Colour is never the only signal: an icon with the tone's localized name marks it.
        tone_html = _tone_marker(tone, _document_locale(context)) if tone in _METRIC_TONES else ""
        symbol = icon_symbol(block.get("icon"))
        icon_html = ""
        if symbol:
            name = _text(block, "icon_label")
            spoken = (
                f'role="img" aria-label="{html.escape(name)}"' if name else 'aria-hidden="true"'
            )
            icon_html = (
                f'<span class="layout-tile{tone_class}" {spoken}>{html.escape(symbol)}</span>'
            )
        delta = _scalar_text(block.get("delta")) or _scalar_text(block.get("trend"))
        description = _text(block, "description") or _text(block, "summary") or _text(block, "dek")
        unit_html = f'<span class="metric-unit">{html.escape(unit)}</span>' if unit else ""
        delta_html = _render_metric_delta(block, delta, metric_format)
        sparkline_html = render_metric_sparkline_svg(
            metric_sparkline(block, time_zone=context.timezone if context else None),
            _METRIC_SPARKLINE_COLORS.get(tone, _METRIC_SPARKLINE_COLORS[""]),
        )
        description_html = (
            f'<p class="metric-description">{html.escape(description)}</p>' if description else ""
        )
        progress_html = _render_progress(block.get("progress"), class_name="metric-progress")
        return (
            f'<section class="block block-metric{tone_class}">'
            f'<p class="metric-label{" has-icon" if icon_html else ""}">'
            f"{icon_html}{html.escape(label)}{tone_html}</p>"
            f'<p class="metric-value">{html.escape(value)}{suffix_html}{unit_html}</p>'
            f"{delta_html}{sparkline_html}{progress_html}{description_html}{child_html}</section>"
        )
    if block_type == "quote":
        byline = _text(block, "byline") or _text(block, "author")
        quote = (
            _text(block, "quote")
            or _text(block, "content")
            or _text(block, "text")
            or _text(block, "body")
        )
        footer = f"<footer>— {html.escape(byline)}</footer>" if byline else ""
        return (
            '<blockquote class="block block-quote">'
            f"<p>{html.escape(quote)}</p>{footer}{child_html}</blockquote>"
        )
    if block_type == "hero":
        subtitle = _text(block, "subtitle") or _text(block, "dek")
        body = _markdown_to_html(content)
        # Mirrors the web renderer's hero media support (a hero can carry a
        # banner image, e.g. an agent-generated cover for a published
        # article, via the same media object shape as figure/card). The web
        # renderer overlays it as a full-bleed background behind the title
        # with a legibility gradient; this print/fallback path keeps it
        # simpler -- a plain banner figure above the title, using the same
        # `_render_card_media` resolution (authorized ref/artifact_id/
        # content_ref, placement, credit) already used by card blocks -- to
        # limit the added rendering complexity in a rarely-served path that
        # also feeds PDF export, where a light, print-conventional layout is
        # preferred over a dark overlay treatment.
        media_html = _render_card_media(block, context=context)
        return (
            '<section class="block block-section block-hero-section">'
            f"{media_html}{_eyebrow(block)}{_heading(title)}"
            f"{f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ''}"
            f"{_render_badges(block.get('badges') or block.get('tags'))}"
            f"{body}{child_html}</section>"
        )
    if block_type in {"kv", "key_value"}:
        variant = _class_token(block.get("variant"), fallback="standard")
        return (
            f'<section class="block block-kv" data-variant="{variant}">'
            f"{heading}{_render_items_as_definitions(block, _document_locale(context))}"
            f"{child_html}</section>"
        )
    if block_type in {"timeline", "steps"}:
        # `steps` shares the timeline renderer but adds a `block-steps`
        # modifier class so CSS can give it a numbered-circle marker instead
        # of a plain time/step label -- the same distinction the web
        # renderer's `.rich-steps` modifier makes on `.rich-timeline`.
        wrapper_class = (
            "block block-timeline block-steps" if block_type == "steps" else "block block-timeline"
        )
        return (
            f'<section class="{wrapper_class}">'
            f"{heading}{_render_timeline(block, _document_locale(context))}{child_html}</section>"
        )
    if block_type == "day_agenda":
        variant = _class_token(block.get("variant"), fallback="timeline")
        return (
            f'<section class="block block-day-agenda" data-variant="{variant}">'
            f"{heading}{_render_day_agenda(block, _document_locale(context).startswith('cs'))}{child_html}</section>"
        )
    if block_type in {"incident_timeline", "checklist", "incident_checklist"}:
        return _render_incident(block, child_html=child_html, heading=heading)
    if block_type in {"source_list"}:
        if (
            context
            and (context.presentation == "pulse" or context.metadata.get("edition_at"))
            and context.citation_numbers
        ):
            return ""
        source_key = next(
            (key for key in ("sources", "source_ids", "citations") if key in block),
            None,
        )
        block_sources = block.get(source_key) if source_key is not None else None
        resolved_sources = (
            _resolve_sources(block_sources, available_sources)
            if block_sources is not None
            else available_sources
        )
        return (
            '<section class="block block-sources">'
            f"{heading}{_render_sources(resolved_sources)}{child_html}</section>"
        )
    if block_type in {"comparison_matrix", "decision_matrix"}:
        number = context.table_numbers.get(id(block)) if context else None
        return (
            f'<section class="block block-{html.escape(block_type)}">{heading}'
            f"{_render_matrix(block, sources=available_sources, number=number, context=context)}{child_html}</section>"
        )
    if block_type == "product_comparison":
        return (
            '<section class="block block-product-comparison">'
            f"{heading}{_render_product_comparison(block, context=context)}{child_html}</section>"
        )
    if block_type in {"select", "date_range", "toggle", "search", "segmented"}:
        shown = _filter_value_text(block, context)
        if not shown:
            # A control with nothing chosen has nothing to print; the live view shows the field.
            return ""
        return f'<section class="block block-filter">{heading}<p>{html.escape(shown)}</p></section>'
    if block_type in {"table", "data_table"}:
        if block_type == "data_table":
            if _data_table_is_hidden(block):
                return ""
            heading = _data_table_heading(
                block, heading, rows=block.get("rows") or block.get("data")
            )
        number = context.table_numbers.get(id(block)) if context else None
        table_html = (
            _render_data_table(block, number=number, context=context)
            if block_type == "data_table"
            else _render_table(block, number=number, context=context)
        )
        return f'<section class="block block-{html.escape(block_type)}">{heading}{table_html}{child_html}</section>'
    if block_type == "chart":
        return (
            '<section class="block block-chart">'
            f"{heading}{_render_chart(block, context)}"
            f"{child_html}</section>"
        )
    if block_type == "mermaid":
        source = _text(block, "source") or _text(block, "code") or content
        return (
            '<section class="block block-mermaid">'
            f"{heading}<pre>{html.escape(source)}</pre>{child_html}</section>"
        )
    if block_type == "code":
        language = _text(block, "language") or _text(block, "lang")
        language_html = f'<p class="code-language">{html.escape(language)}</p>' if language else ""
        return (
            '<section class="block block-code">'
            f"{heading}{language_html}<pre><code>{html.escape(content)}</code></pre>"
            f"{child_html}</section>"
        )
    if block_type in {"link", "link_preview"}:
        return _render_link(block, child_html=child_html, heading=heading)
    if block_type == "figure":
        number = context.figure_numbers.get(id(block)) if context else None
        return _render_figure(
            block,
            child_html=child_html,
            heading=heading,
            number=number,
            context=context,
        )
    if block_type == "video":
        return _render_video(block, heading=heading, context=context)
    if block_type == "model":
        from cognis.rendering.rich_native import model_frames

        frames = model_frames(block, context.language if context else None)
        alternative = "".join(
            f"<p>{html.escape(block[field])}</p>"
            for field in ("description", "change_description")
            if block.get(field)
        )
        return f'<section class="block block-model">{heading}{alternative}{frames}</section>'
    if block_type == "quiz" and context:
        start = len(context.quiz_questions) + 1
        items = []
        for question in block["questions"]:
            context.quiz_questions.append({**question, "math": block.get("math") is True})
            lines = "<br>".join(
                context.math_page.prose(line, context.language)
                if block.get("math") is True
                else html.escape(line)
                for line in quiz_lines(question, context.language)
            )
            items.append(f'<li style="break-inside:avoid">{lines}<br>________________</li>')
        return f'<section class="block block-quiz">{heading}<ol start="{start}">{"".join(items)}</ol></section>'
    if block_type == "step_timer":
        return _render_step_timer(block, heading=heading, context=context)
    if block_type == "divider":
        return f'<section class="block block-divider"><hr>{child_html}</section>'
    if block_type == "custom":
        # Static HTML and PDF never run custom code; they show the declared fallback.
        fallback = _text(block, "fallback")
        body = (
            _markdown_to_html(fallback)
            if fallback
            else '<p class="action-note">Interactive view. Open the live document to use it.</p>'
        )
        return (
            '<section class="block block-custom">'
            f"{heading}{_render_card_media(block, context=context)}{body}</section>"
        )
    if block_type == "person_profile":
        # A profile is the live viewer's side panel for a selected person, not page content.
        return ""
    if block_type in LIVE_BLOCK_STATIC_NOTES:
        fallback = _text(block, "fallback")
        body = (
            _markdown_to_html(fallback)
            if fallback
            else f'<p class="action-note">{html.escape(live_block_static_note(block_type, context.language if context else None))}</p>'
        )
        # Exports list no query gallery rows; its picture for rows without one stands
        # in for them, next to the text fallback.
        picture = (
            _render_card_media({"media": block["fallback_image"]}, context=context)
            if block_type == "gallery" and isinstance(block.get("fallback_image"), dict)
            else ""
        )
        return f'<section class="block block-{block_type}">{heading}{picture}{body}</section>'
    return f'<section class="block block-{html.escape(block_type)}">{heading}{_markdown_to_html(content) if content else _render_key_values(block)}{child_html}</section>'


def _heading(title: str) -> str:
    return f"<h2>{html.escape(title)}</h2>" if title else ""


def _with_section_link(heading: str, link: Any) -> str:
    """A section's trailing action link, inside its heading so it stays on the title's line."""

    closing = re.search(r"</h[1-6]>$", heading)
    anchor = _section_link_html(link)
    if not (closing and anchor):
        return heading
    return f"{heading[: closing.start()]}{anchor}{closing.group(0)}"


def _section_link_html(link: Any) -> str:
    """The anchor of a section's action link, or nothing when it has no usable label and href."""

    if not isinstance(link, dict):
        return ""
    label, href = link.get("label"), section_link_href(link.get("href"))
    if not (isinstance(label, str) and href):
        return ""
    return (
        f'<a class="section-link" href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'
    )


def _text(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    return value if isinstance(value, str) else ""


def _first_present(mapping: dict[str, Any], *keys: str) -> object:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _scalar_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    return ""


def _class_token(value: object, *, fallback: str) -> str:
    token = re.sub(r"[^a-z0-9_-]+", "-", _scalar_text(value).strip().lower()).strip("-")
    return token or fallback


def _block_presentation_attributes(block: dict[str, Any]) -> str:
    attributes: list[str] = []
    if surface := _text(block, "surface"):
        attributes.append(f'data-surface="{html.escape(surface, quote=True)}"')
    span = block.get("span")
    if isinstance(span, int) and not isinstance(span, bool):
        attributes.append(f'data-span="{span}"')
    if layout := _text(block, "layout"):
        attributes.append(f'data-layout="{html.escape(layout, quote=True)}"')
    return (" " + " ".join(attributes)) if attributes else ""


def _render_progress(value: object, *, class_name: str) -> str:
    if not isinstance(value, dict):
        return ""
    current = value.get("value")
    maximum = value.get("max")
    if (
        not isinstance(current, (int, float))
        or isinstance(current, bool)
        or not isinstance(maximum, (int, float))
        or isinstance(maximum, bool)
        or maximum <= 0
    ):
        return ""
    label = _text(value, "label") or "Progress"
    text = f"{label}: {_scalar_text(current)} of {_scalar_text(maximum)}"
    return (
        f'<div class="{class_name}"><span>{html.escape(text)}</span>'
        f'<progress value="{current}" max="{maximum}" aria-label="{html.escape(text, quote=True)}">'
        f"{html.escape(text)}</progress></div>"
    )


def _explicit_columns(block: dict[str, Any]) -> int:
    """Return an author-specified column count (1-4), or 0 for auto-fit.

    Mirrors the web renderer's column-count behavior: an unset/invalid value
    must resolve to 0 (not clamped up to 1), so the caller can fall back to
    the CSS auto-fit default instead of forcing a single column.
    """

    layout = block.get("layout")
    layout_columns = layout.get("columns") if isinstance(layout, dict) else None
    raw = block.get("columns", layout_columns)
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(1, min(4, value)) if value > 0 else 0


# Chart widths follow the print layout (A4 between 17 mm margins, 10pt root font),
# which also gives the static HTML usable sizes: each chart is drawn at the CSS pixel
# width of its column, so its 11-12px axis text is not scaled down in narrow columns.
_PX_PER_MM = 96 / 25.4
_PRINT_REM = 10 * 96 / 72
PRINT_CONTENT_WIDTH = 176 * _PX_PER_MM
# `.presentation-pulse .page` keeps its 1.25rem screen inset in print.
_PULSE_PAGE_INSET = 1.25 * _PRINT_REM
_PRINT_GRID_GAP = 5 * _PX_PER_MM
_PULSE_SIDE_MIN = 42 * _PX_PER_MM
# .chart-visual padding and block surface padding, both sides.
_CHART_VISUAL_INSET = 2 * 0.55 * _PRINT_REM
_SURFACE_INSET = 2 * 0.75 * _PRINT_REM
# Padding plus the border each surface draws (outlined: 1px around, accent: .25rem left).
_SURFACE_INSETS = {
    "subtle": _SURFACE_INSET,
    "outlined": _SURFACE_INSET + 2,
    "raised": _SURFACE_INSET,
    "accent": _SURFACE_INSET + 0.25 * _PRINT_REM,
}
CHART_HEIGHT = 290.0
PULSE_CHART_HEIGHT = 190.0
# Print grids whose tracks would give a chart less than this stack into one column.
_MIN_PRINT_CHART_TRACK = 200.0


def _contains_chart(value: object) -> bool:
    if isinstance(value, dict):
        return value.get("type") == "chart" or any(_contains_chart(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_chart(item) for item in value)
    return False


def _child_blocks(block: dict[str, Any]) -> list[dict[str, Any]]:
    children = (
        block.get("blocks") if isinstance(block.get("blocks"), list) else block.get("children")
    )
    if not isinstance(children, list):
        return []
    return [child for child in children if isinstance(child, dict)]


def _print_stacks(block: dict[str, Any], width: float, pulse: bool) -> bool:
    """Whether a grid-like block prints as a single column because a chart in it would
    get a cell too narrow for readable chart text."""

    children = _child_blocks(block)
    placed = _placed_widths(block, children, width, pulse)
    return any(
        cell < _MIN_PRINT_CHART_TRACK and _contains_chart(child)
        for child, cell in zip(children, placed, strict=True)
    )


def _surface_inset(block: dict[str, Any]) -> float:
    return _SURFACE_INSETS.get(_text(block, "surface") or "", 0.0)


def _track_widths(block: dict[str, Any], width: float, pulse: bool) -> tuple[float, ...]:
    """Column widths of a grid-like block in print, mirroring its CSS tracks."""

    block_type = block.get("type")
    if block_type not in {"columns", "grid", "card_grid"}:
        return ()
    layout = _text(block, "layout")
    if block_type == "grid" and layout in {"split-2-1", "split-1-2"}:
        fractions: tuple[float, ...] = (2.0, 1.0) if layout == "split-2-1" else (1.0, 2.0)
    elif columns := _explicit_column_count(block):
        fractions = (1.0,) * columns
    elif block_type == "grid" and layout == "equal":
        fractions = (1.0,)
    elif pulse and block_type == "columns":
        available = width - _PRINT_GRID_GAP
        side = max(_PULSE_SIDE_MIN, available * 0.8 / 2.35)
        return (available - side, side)
    else:
        # Print replaces auto-fit (which WeasyPrint lays out as one column) with two.
        fractions = (1.0, 1.0)
    available = width - _PRINT_GRID_GAP * (len(fractions) - 1)
    return tuple(available * fraction / sum(fractions) for fraction in fractions)


def _child_widths(
    block: dict[str, Any], children: list[dict[str, Any]], width: float, pulse: bool
) -> list[float]:
    """Width each child is laid out in, following grid auto-placement with spans."""

    if _print_stacks(block, width, pulse):
        return [width - _surface_inset(block)] * len(children)
    return _placed_widths(block, children, width, pulse)


def _placed_widths(
    block: dict[str, Any], children: list[dict[str, Any]], width: float, pulse: bool
) -> list[float]:
    inner = width - _surface_inset(block)
    tracks = _track_widths(block, inner, pulse)
    if not tracks:
        return [inner] * len(children)
    widths: list[float] = []
    cursor = 0
    for child in children:
        span = child.get("span")
        span = (
            min(len(tracks), span)
            if isinstance(span, int) and not isinstance(span, bool) and span > 1
            else 1
        )
        if cursor + span > len(tracks):
            cursor = 0
        widths.append(sum(tracks[cursor : cursor + span]) + _PRINT_GRID_GAP * (span - 1))
        cursor = (cursor + span) % len(tracks)
    return widths


def _explicit_column_count(block: dict[str, Any]) -> int:
    """Column count forced by an inline style, or 0 when CSS decides."""

    layout = _text(block, "layout")
    if layout in {"split-2-1", "split-1-2"}:
        return 0
    columns = _explicit_columns(block)
    if layout == "equal" and not columns:
        for key in ("blocks", "items", "cards"):
            children = block.get(key)
            if isinstance(children, list) and children:
                return max(1, min(4, len(children)))
    return columns


def _explicit_columns_style(block: dict[str, Any]) -> str:
    """Return an inline `style` attribute forcing an explicit column count.

    Deliberately NOT a CSS custom property: WeasyPrint's grid layout raises
    `TypeError: 'FunctionBlock' object is not subscriptable` on
    `repeat(var(--x, auto-fit), minmax(...))`. An inline
    `grid-template-columns` override (which always wins over the class rule
    regardless of specificity) avoids `var()` inside `repeat()`/`minmax()`
    entirely while still letting an explicit author column count take
    effect in both the static/web HTML and the PDF export.
    """

    columns = _explicit_column_count(block)
    if not columns:
        return ""
    return f' style="grid-template-columns: repeat({columns}, minmax(0, 1fr))"'


def _news_byline(block: dict[str, Any], cs: bool) -> str:
    parts = [_text(block, "outlet")]
    if block.get("published_at") and block.get("edition_at"):
        start = datetime.fromisoformat(block["published_at"])
        end = datetime.fromisoformat(block["edition_at"])
        minutes = int((end - start).total_seconds() // 60)
        age = (
            f"{minutes} min"
            if minutes < 60
            else f"{minutes // 60} h"
            if minutes < 1440
            else f"{minutes // 1440} d"
        )
        parts.append(f"před {age}" if cs else f"{age} ago")
    if block.get("topic"):
        parts.append(_text(block, "topic"))
    return html.escape(" · ".join(parts))


def _render_card(
    block: dict[str, Any],
    *,
    block_type: str,
    heading: str,
    content: str,
    child_html: str,
    available_sources: list[dict[str, Any]],
    context: PublicationContext | None,
) -> str:
    variant = _class_token(block.get("variant"), fallback="compact")
    tone = _class_token(block.get("tone"), fallback="neutral")
    description = _text(block, "description") or _text(block, "summary") or _text(block, "subtitle")
    dek = _text(block, "dek")
    icon = icon_symbol(block.get("icon") or block.get("emoji"))
    refs = block.get("citations") or block.get("source_ids") or block.get("sources")
    resolved_sources = _resolve_sources(refs, available_sources)
    href = _safe_href(_text(block, "href") or _text(block, "url"))
    if not href and variant in {"editorial", "feature", "visual"} and len(resolved_sources) == 1:
        href = _safe_href(_text(resolved_sources[0], "url") or _text(resolved_sources[0], "href"))
    title = _block_title(block)
    open_end = heading.find(">") + 1
    if href and title and html.escape(title) in heading[open_end:]:
        linked_title = (
            f'<a class="card-headline-link" href="{html.escape(href, quote=True)}">'
            f"{html.escape(title)}</a>"
        )
        # Link the visible title, never a match inside the heading's own id attribute.
        heading = heading[:open_end] + heading[open_end:].replace(
            html.escape(title), linked_title, 1
        )
    citation_token = (
        block["_citation_token"] if isinstance(block.get("_citation_token"), dict) else block
    )
    citations = (
        context.cite(refs, available_sources, token=citation_token)
        if context and refs is not None
        else _render_source_links(refs, available_sources)
    )
    icon_html = (
        f'<span class="card-icon" aria-hidden="true">{html.escape(icon)}</span>' if icon else ""
    )
    dek_html = f'<p class="card-dek">{html.escape(dek)}</p>' if dek else ""
    body = _markdown_to_html(content or description)
    media_html = _render_card_media(
        block,
        context=context,
        placement_override="top" if variant == "visual" else None,
    )
    if block_type == "card" and variant == "news":
        style = "row" if block.get("compact") else "lead" if block.get("lead") else "secondary"
        line = _news_byline(block, _document_locale(context).startswith("cs"))
        return (
            f'<article class="block block-card story {style}">{media_html}'
            f"<div><small>{line}</small>{heading}<p>{html.escape(content)}</p></div></article>"
        )
    if block_type == "callout" and variant == "focus":
        return _render_focus_callout(
            block,
            heading=heading,
            body=body,
            icon=icon,
            context=context,
            child_html=child_html,
        )
    rendered_variant = variant if variant != "visual" or media_html else "feature"
    return (
        f'<section class="block block-{html.escape(block_type)} '
        f'card-variant-{rendered_variant} tone-{tone}">'
        f"{media_html}{icon_html}{heading}{dek_html}{body}{citations}{child_html}</section>"
    )


def _render_card_media(
    block: dict[str, Any],
    *,
    context: PublicationContext | None,
    placement_override: str | None = None,
) -> str:
    raw_media = block.get("media")
    media = raw_media if isinstance(raw_media, dict) else {}
    reference = media_reference(block, context.assets) if context else None
    resolved = (
        context.media_resolver(reference, context.render_target)
        if context and context.media_resolver and reference
        else None
    )
    source = _safe_resolved_media(resolved) or _safe_image_src(
        _scalar_text(media.get("src") or media.get("url") or media.get("href"))
    )
    if not source:
        return ""
    alt = _scalar_text(media.get("alt")) or _block_title(block)
    credit = _scalar_text(media.get("credit"))
    width = _positive_dimension(media.get("width"))
    height = _positive_dimension(media.get("height"))
    dimensions = (
        f' width="{width}" height="{height}"' if width is not None and height is not None else ""
    )
    placement = placement_override or _class_token(media.get("placement"), fallback="top")
    if placement not in {"top", "background", "leading", "aside"}:
        placement = "top"
    caption = f"<figcaption>{html.escape(credit)}</figcaption>" if credit else ""
    return (
        f'<figure class="card-media media-placement-{placement}">'
        f'<img src="{html.escape(source, quote=True)}" alt="{html.escape(alt, quote=True)}"'
        f'{dimensions} loading="eager" decoding="sync">'
        f"{caption}</figure>"
    )


def _product_cell_class(product: dict[str, Any]) -> str:
    return ' class="recommended"' if product.get("recommended") is True else ""


def _render_product_comparison(block: dict[str, Any], *, context: PublicationContext | None) -> str:
    """Static/PDF product cards (image first) followed by the comparison table."""

    criteria = _object_list(block.get("criteria"))
    products = _object_list(block.get("products"))
    dek = _text(block, "dek")
    cards: list[str] = []
    for product in products:
        title = _text(product, "title")
        recommended = product.get("recommended") is True
        badge = _text(product, "badge") or ("Recommended" if recommended else "")
        media = _object_list(product.get("media"))
        media_html = (
            _render_card_media(
                {"media": media[0], "title": title}, context=context, placement_override="top"
            )
            if media
            else ""
        )
        raw_price = product.get("price")
        price_data: dict[str, Any] = raw_price if isinstance(raw_price, dict) else {}
        price = product_price_text(price_data)
        price_note = _text(price_data, "note")
        href = _safe_href(_text(product, "href"))
        shop = _text(product, "shop") or (
            (urlsplit(href).hostname or "").removeprefix("www.") if href else ""
        )
        brand = _text(product, "brand")
        facts = "".join(
            [
                f'<span class="product-brand">{html.escape(brand)}</span> ' if brand else "",
                f'<strong class="product-price">{html.escape(price)}</strong> ' if price else "",
                f'<span class="product-price-note">{html.escape(price_note)}</span>'
                if price_note
                else "",
            ]
        )
        raw_values = product.get("values")
        values: dict[str, Any] = raw_values if isinstance(raw_values, dict) else {}
        chip_items = []
        for criterion in criteria:
            value = product_criterion_text(product, criterion)
            if criterion.get("kind") == "price" or not value:
                continue
            raw = values.get(_text(criterion, "key"))
            note = _text(raw, "note") if isinstance(raw, dict) else ""
            chip_items.append(
                f"<li><span>{html.escape(_text(criterion, 'label'))}</span> "
                f"<strong>{html.escape(value)}</strong>"
                + (f" <small>{html.escape(note)}</small>" if note else "")
                + "</li>"
            )
        chips = "".join(chip_items)
        pros = "".join(f"<li>{html.escape(str(item))}</li>" for item in product.get("pros") or [])
        cons = "".join(f"<li>{html.escape(str(item))}</li>" for item in product.get("cons") or [])
        summary = _text(product, "summary")
        parts = [
            media_html,
            f'<p class="product-badge">{html.escape(badge)}</p>' if badge else "",
            f"<h4>{html.escape(title)}</h4>",
            f'<p class="product-facts">{facts}</p>' if facts else "",
            f'<p class="product-summary">{html.escape(summary)}</p>' if summary else "",
            f'<ul class="product-criteria">{chips}</ul>' if chips else "",
            f'<ul class="product-pros">{pros}</ul>' if pros else "",
            f'<ul class="product-cons">{cons}</ul>' if cons else "",
            f'<a class="product-link" href="{html.escape(href, quote=True)}">'
            f"{html.escape(shop or 'Shop')}</a>"
            if href
            else "",
        ]
        cards.append(
            f'<article class="product-card{" recommended" if recommended else ""}">'
            f"{''.join(parts)}</article>"
        )
    table = ""
    if criteria and len(products) > 1:
        header = "".join(
            f'<th scope="col"{_product_cell_class(product)}>'
            f"{html.escape(_text(product, 'title'))}</th>"
            for product in products
        )
        rows = "".join(
            f'<tr><th scope="row">{html.escape(_text(criterion, "label"))}</th>'
            + "".join(
                f"<td{_product_cell_class(product)}>"
                f"{html.escape(product_criterion_text(product, criterion) or '—')}</td>"
                for product in products
            )
            + "</tr>"
            for criterion in criteria
        )
        table = (
            '<div class="table-scroll"><table class="product-table">'
            f"<thead><tr><td></td>{header}</tr></thead><tbody>{rows}</tbody></table></div>"
        )
    dek_html = f'<p class="dek">{html.escape(dek)}</p>' if dek else ""
    return f'{dek_html}<div class="product-cards">{"".join(cards)}</div>{table}'


def _positive_dimension(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        dimension = int(value)
    except (TypeError, ValueError):
        return None
    return dimension if 0 < dimension <= 10000 else None


# Blocks whose title names no section of the document, so the contents leave them out.
_NOT_SECTIONS = frozenset(
    {"hero", "divider", "select", "date_range", "toggle", "search", "segmented"}
)


def _block_title(block: dict[str, Any]) -> str:
    return _text(block, "title") or _text(block, "label") or _text(block, "name")


def _navigation_title(block: dict[str, Any]) -> str:
    title = _block_title(block)
    if title or str(block.get("type") or "") != "markdown":
        return title
    match = re.search(r"^#{1,4}\s+(.+?)\s*#*\s*$", _block_content(block), re.MULTILINE)
    return match.group(1).strip() if match else ""


def _block_content(block: dict[str, Any]) -> str:
    # `summary` is accepted as a body-text alias for blocks with no separate
    # summary display slot (e.g. callout, action). Blocks that already show
    # `dek`/`description` separately (card, dashboard, metric) pop or read
    # those keys independently before/around this call, so this fallback
    # must not include them here or the same text would render twice.
    return (
        _text(block, "content")
        or _text(block, "text")
        or _text(block, "body")
        or _text(block, "summary")
    )


def _object_list(value: object) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _toc_override(metadata: dict[str, Any]) -> bool | None:
    value = metadata.get("toc")
    if isinstance(value, bool):
        return value
    if isinstance(value, dict) and isinstance(value.get("enabled"), bool):
        return bool(value["enabled"])
    show_toc = metadata.get("show_toc")
    return show_toc if isinstance(show_toc, bool) else None


def _document_substance(value: object) -> tuple[int, int]:
    if isinstance(value, str):
        return len(value.strip()), 0
    if isinstance(value, list):
        totals = [_document_substance(item) for item in value]
        return sum(item[0] for item in totals), sum(item[1] for item in totals)
    if not isinstance(value, dict):
        return 0, 0
    structure = int(
        str(value.get("type") or "")
        in {"table", "comparison_matrix", "decision_matrix", "figure", "chart", "code", "mermaid"}
    )
    characters = 0
    structures = structure
    for key, item in value.items():
        if key in {"id", "anchor", "type", "variant", "url", "src"}:
            continue
        nested_characters, nested_structures = _document_substance(item)
        characters += nested_characters
        structures += nested_structures
    return characters, structures


def _is_substantial_document(blocks: list[dict[str, Any]], top_level_headings: int) -> bool:
    if top_level_headings < 4:
        return False
    characters, structures = _document_substance(blocks)
    return (
        characters >= 4_000
        or (characters >= 2_400 and structures >= 2)
        or (characters >= 1_500 and structures >= 4)
        or (top_level_headings >= 10 and characters >= 3_000)
    )


def _toc_depth(metadata: dict[str, Any]) -> int:
    value = metadata.get("toc")
    raw_depth = value.get("depth") if isinstance(value, dict) else metadata.get("toc_depth")
    return 2 if raw_depth == 2 else 3 if raw_depth == 3 else 4


def _numbering_enabled(metadata: dict[str, Any], kind: str) -> bool:
    if metadata.get("presentation") == "pulse":
        return False
    publication = metadata.get("publication")
    if isinstance(publication, dict):
        value = publication.get(f"number_{kind}", publication.get("numbering"))
        if isinstance(value, bool):
            return value
    value = metadata.get(f"number_{kind}")
    if isinstance(value, bool):
        return value
    return publication if isinstance(publication, bool) else False


def _source_title(source: dict[str, Any]) -> str:
    return (
        _block_title(source) or _text(source, "url") or _text(source, "href") or "Untitled source"
    )


def _source_identity(source: dict[str, Any]) -> str:
    explicit = _scalar_text(source.get("id") or source.get("key") or source.get("citation_id"))
    if explicit:
        return f"id:{explicit.strip().lower()}"
    doi = _normalize_doi(_text(source, "doi"))
    if doi:
        return f"doi:{doi.lower()}"
    url = _safe_href(_text(source, "url") or _text(source, "href"))
    if url:
        return f"url:{url.rstrip('/').lower()}"
    authors = _source_authors(source)
    year = _scalar_text(source.get("year"))
    return f"meta:{authors.lower()}|{_source_title(source).lower()}|{year}"


def _deduplicate_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source in sources:
        identity = _source_identity(source)
        if identity not in seen:
            seen.add(identity)
            result.append(source)
    return result


def _source_authors(source: dict[str, Any]) -> str:
    value = source.get("authors", source.get("author"))
    if isinstance(value, list):
        return ", ".join(str(item) for item in value if str(item).strip())
    return _scalar_text(value)


def _normalize_doi(value: str) -> str:
    return re.sub(r"^(?:https?://doi\.org/|doi:\s*)", "", value.strip(), flags=re.IGNORECASE)


def _render_toc(context: PublicationContext) -> str:
    entries = [entry for entry in context.headings if entry.level <= context.toc_depth]
    roots: list[tuple[HeadingEntry, list[Any]]] = []
    stack: list[tuple[HeadingEntry, list[Any]]] = []
    for entry in entries:
        node: tuple[HeadingEntry, list[Any]] = (entry, [])
        while stack and stack[-1][0].level >= entry.level:
            stack.pop()
        target = stack[-1][1] if stack else roots
        target.append(node)
        stack.append(node)

    def render_nodes(nodes: list[tuple[HeadingEntry, list[Any]]]) -> str:
        items = []
        for entry, children in nodes:
            nested = render_nodes(children) if children else ""
            items.append(
                f'<li data-level="{entry.level}">'
                f'<a href="#{html.escape(entry.anchor, quote=True)}">'
                f"{html.escape(entry.title)}</a>{nested}</li>"
            )
        return f"<ol>{''.join(items)}</ol>"

    return (
        '<button class="toc-backdrop" type="button" data-toc-backdrop '
        'aria-label="Close table of contents"></button>'
        '<aside class="document-toc" id="document-toc" aria-label="Table of contents">'
        '<header class="toc-drawer-header"><strong>Contents</strong>'
        '<button class="action" type="button" data-toc-close '
        'aria-label="Close table of contents">'
        '<svg viewBox="0 0 24 24" aria-hidden="true">'
        '<path d="m6 6 12 12M18 6 6 18"/></svg></button></header>'
        '<nav aria-label="Table of contents"><h2 class="toc-title">Contents</h2>'
        f"{render_nodes(roots)}</nav></aside>"
    )


@cache
def _emoji_font_data_url() -> str:
    """Return the vendored OFL Noto Emoji font as an offline data URL."""

    encoded = base64.b64encode(_EMOJI_FONT_PATH.read_bytes()).decode("ascii")
    return f"data:font/ttf;base64,{encoded}"


def _emoji_markup(sequence: str) -> str:
    """Render one intact emoji grapheme with the vendored monochrome font."""

    accessible = html.escape(sequence, quote=True)
    escaped = html.escape(sequence)
    return (
        f'<span class="emoji" role="img" aria-label="{accessible}">'
        f'<span class="emoji-glyph" aria-hidden="true">{escaped}</span></span>'
    )


def _is_emoji_base(value: int) -> bool:
    return (
        0x1F000 <= value <= 0x1FAFF
        or 0x2300 <= value <= 0x23FF
        or 0x2600 <= value <= 0x27BF
        or value
        in {
            0x00A9,
            0x00AE,
            0x203C,
            0x2049,
            0x2122,
            0x2139,
            0x2194,
            0x2195,
            0x2196,
            0x2197,
            0x2198,
            0x2199,
            0x21A9,
            0x21AA,
            0x3030,
            0x303D,
            0x3297,
            0x3299,
        }
    )


def _is_default_emoji_presentation(value: int) -> bool:
    return 0x1F000 <= value <= 0x1FAFF or value in {
        0x231A,
        0x231B,
        0x23E9,
        0x23EA,
        0x23EB,
        0x23EC,
        0x23F0,
        0x23F3,
        0x25FD,
        0x25FE,
        0x2614,
        0x2615,
        0x2648,
        0x2649,
        0x264A,
        0x264B,
        0x264C,
        0x264D,
        0x264E,
        0x264F,
        0x2650,
        0x2651,
        0x2652,
        0x2653,
        0x267F,
        0x2693,
        0x26A1,
        0x26AA,
        0x26AB,
        0x26BD,
        0x26BE,
        0x26C4,
        0x26C5,
        0x26CE,
        0x26D4,
        0x26EA,
        0x26F2,
        0x26F3,
        0x26F5,
        0x26FA,
        0x26FD,
        0x2705,
        0x270A,
        0x270B,
        0x2728,
        0x274C,
        0x274E,
        0x2753,
        0x2754,
        0x2755,
        0x2757,
        0x2795,
        0x2796,
        0x2797,
        0x27B0,
        0x27BF,
        0x2B1B,
        0x2B1C,
        0x2B50,
        0x2B55,
    }


def _consume_emoji_component(source: str, start: int) -> int:
    if start >= len(source) or not _is_emoji_base(ord(source[start])):
        return start
    cursor = start + 1
    if cursor < len(source) and ord(source[cursor]) in {_EMOJI_TEXT_SELECTOR, _EMOJI_SELECTOR}:
        cursor += 1
    if cursor < len(source) and 0x1F3FB <= ord(source[cursor]) <= 0x1F3FF:
        cursor += 1
    if ord(source[start]) == 0x1F3F4:
        while cursor < len(source) and 0xE0020 <= ord(source[cursor]) <= 0xE007E:
            cursor += 1
        if cursor < len(source) and ord(source[cursor]) == _EMOJI_CANCEL_TAG:
            cursor += 1
    return cursor


def _emoji_spans(source: str) -> list[tuple[int, int, bool]]:
    """Return complete emoji grapheme spans and whether they request text presentation."""

    spans: list[tuple[int, int, bool]] = []
    cursor = 0
    while cursor < len(source):
        start = cursor
        value = ord(source[cursor])
        if source[cursor] in "0123456789#*" and cursor + 1 < len(source):
            end = cursor + 1
            if ord(source[end]) == _EMOJI_SELECTOR:
                end += 1
            if end < len(source) and ord(source[end]) == _EMOJI_KEYCAP:
                spans.append((start, end + 1, False))
                cursor = end + 1
                continue
        if 0x1F1E6 <= value <= 0x1F1FF:
            end = cursor + 1
            if end < len(source) and 0x1F1E6 <= ord(source[end]) <= 0x1F1FF:
                end += 1
            spans.append((start, end, False))
            cursor = end
            continue
        end = _consume_emoji_component(source, cursor)
        # Preserve any otherwise unsupported base plus a presentation selector
        # as one grapheme instead of leaking a detached VS15/VS16 character.
        if (
            end == cursor
            and cursor + 1 < len(source)
            and ord(source[cursor + 1])
            in {
                _EMOJI_TEXT_SELECTOR,
                _EMOJI_SELECTOR,
            }
        ):
            end = cursor + 2
        if end == cursor:
            cursor += 1
            continue
        while end < len(source) and ord(source[end]) == _EMOJI_ZWJ:
            component_end = _consume_emoji_component(source, end + 1)
            if component_end == end + 1:
                break
            end = component_end
        values = tuple(map(ord, source[start:end]))
        text_presentation = _EMOJI_TEXT_SELECTOR in values or (
            _EMOJI_SELECTOR not in values and not _is_default_emoji_presentation(ord(source[start]))
        )
        spans.append((start, end, text_presentation))
        cursor = end
    return spans


def _substitute_emoji(fragment: str) -> str:
    """Replace complete emoji graphemes with deterministic offline SVG."""

    if not any(
        _is_emoji_base(ord(char)) or ord(char) in {_EMOJI_SELECTOR, _EMOJI_KEYCAP}
        for char in fragment
    ):
        return fragment
    soup = BeautifulSoup(fragment, "html.parser")
    for node in list(soup.find_all(string=True)):
        if node.parent and node.parent.name in {"code", "pre", "style", "script"}:
            continue
        source = str(node)
        spans = _emoji_spans(source)
        if not spans:
            continue
        parts: list[PageElement | str] = []
        cursor = 0
        for start, end, text_presentation in spans:
            if start > cursor:
                parts.append(source[cursor:start])
            sequence = source[start:end]
            if text_presentation:
                parts.append(sequence)
            else:
                emoji_fragment = BeautifulSoup(_emoji_markup(sequence), "html.parser")
                parts.extend(list(emoji_fragment.contents))
            cursor = end
        if cursor < len(source):
            parts.append(source[cursor:])
        node.replace_with(*parts)
    return str(soup)


def _render_bibliography(context: PublicationContext) -> str:
    if not context.citation_numbers:
        return ""
    ordered = sorted(context.citation_numbers.items(), key=lambda item: item[1])
    entries = []
    for identity, number in ordered:
        source = context.source_by_identity[identity]
        authors = html.escape(_source_authors(source))
        title = html.escape(_source_title(source))
        publication = (
            _text(source, "publication") or _text(source, "publisher") or _text(source, "site")
        )
        year = html.escape(
            _scalar_text(source.get("year") or source.get("date") or source.get("published_at"))
        )
        accessed = html.escape(_scalar_text(source.get("accessed") or source.get("accessed_at")))
        doi = _normalize_doi(_text(source, "doi"))
        url = _safe_href(_text(source, "url") or _text(source, "href"))
        parts = [
            f"{authors}," if authors else "",
            f"“{title},”",
            f"<em>{html.escape(publication)}</em>," if publication else "",
            f"{year}." if year else "",
        ]
        locator = ""
        if doi:
            safe_doi_text = html.escape(doi)
            safe_doi_href = html.escape(f"https://doi.org/{doi}", quote=True)
            locator = f' doi: <a href="{safe_doi_href}">{safe_doi_text}</a>.'
        elif url:
            locator = f' [Online]. Available: <a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>.'
        accessed_html = f" Accessed: {accessed}." if accessed else ""
        backrefs = context.citation_backrefs.get(identity, [])
        backref_links = "".join(
            f'<span class="citation-backref-item">'
            f'<a class="citation-backref" href="#{ref_id}" aria-label="Return to citation {index + 1}">{index + 1}</a>'
            f"{',' if index < len(backrefs) - 1 else ''}"
            f"</span>"
            for index, ref_id in enumerate(backrefs)
        )
        backref_html = (
            f'<span class="citation-backrefs" aria-label="Return to citations">'
            f'<span aria-hidden="true">↩ </span>{backref_links}</span>'
            if backref_links
            else ""
        )
        entries.append(
            f'<li id="{context.reference_ids[identity]}"><span class="reference-number">[{number}]</span>'
            f'<span class="reference-content">{" ".join(part for part in parts if part)}'
            f"{locator}{accessed_html} {backref_html}</span></li>"
        )
    dedicated = _dedicated_references_page(context, ordered)
    pagination_class = "bibliography-dedicated" if dedicated else "bibliography-compact"
    return (
        f'<section class="bibliography {pagination_class}" '
        f'aria-labelledby="{context.references_heading_id}">'
        f'<h2 id="{context.references_heading_id}">References</h2>'
        f"<ol>{''.join(entries)}</ol></section>"
    )


def _dedicated_references_page(context: PublicationContext, ordered: list[tuple[str, int]]) -> bool:
    if context.presentation == "pulse":
        return False
    preference = context.metadata.get("references", context.metadata.get("bibliography"))
    if isinstance(preference, dict):
        explicit = preference.get("dedicated_page", preference.get("page"))
        if isinstance(explicit, bool):
            return explicit
    if isinstance(preference, bool):
        return preference
    estimated_length = sum(
        len(_source_authors(context.source_by_identity[identity]))
        + len(_source_title(context.source_by_identity[identity]))
        + len(_text(context.source_by_identity[identity], "url"))
        + len(_text(context.source_by_identity[identity], "doi"))
        for identity, _number in ordered
    )
    return len(ordered) >= 8 or estimated_length >= 2400


def _string_list(value: object) -> list[str]:
    return [str(item) for item in value if str(item).strip()] if isinstance(value, list) else []


def _safe_href(url: str) -> str:
    return url if url.strip().lower().startswith(_ALLOWED_HREF_PROTOCOLS) else ""


def _safe_image_src(value: str) -> str:
    """Accept an authored image source only when it cannot load or run anything."""
    source = value.strip()
    lowered = source.lower()
    if re.match(r"^data:image/(?:png|jpeg|gif|webp);base64,[a-z0-9+/=\s]+$", source, re.I):
        return source
    if lowered.startswith("data:image/svg+xml,"):
        svg = unquote(source.split(",", 1)[1]).strip()
        unsafe = (
            not svg.lower().startswith("<svg")
            or len(svg) > 100_000
            or re.search(
                r"<(?:script|foreignobject|image|use)\b|"
                r"\bon[a-z]+\s*=|\b(?:href|xlink:href)\s*=|url\s*\(",
                svg,
                re.I,
            )
        )
        return "" if unsafe else source
    # Standalone HTML is also the trusted PDF input. Never embed remote image
    # resources here: keep the safe external link/caption while preventing
    # browser viewers and PDF engines from issuing network requests.
    return ""


def _safe_resolved_media(media: ResolvedMedia | None) -> str:
    if media is None or not media.mime_type.lower().startswith("image/"):
        return ""
    source = media.src.strip()
    if source.startswith("/api/v1/deliverables/"):
        return source
    # Resolvers embed SVG only from the sanitized media read, as base64.
    if media.mime_type.lower() == "image/svg+xml" and re.fullmatch(
        r"data:image/svg\+xml;base64,[A-Za-z0-9+/=]+", source
    ):
        return source
    return _safe_image_src(source)


def _render_source_links(source_values: object, available_sources: list[dict[str, Any]]) -> str:
    resolved = _resolve_sources(source_values, available_sources)
    if not resolved:
        return ""
    links = []
    for index, source in enumerate(resolved, start=1):
        title = _block_title(source) or f"Source {index}"
        url = _safe_href(_text(source, "url") or _text(source, "href"))
        links.append(
            f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>'
            if url
            else f"<span>{html.escape(title)}</span>"
        )
    return f'<span class="citation-links">{" ".join(links)}</span>'


def _render_research_answer(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]],
    child_html: str,
    context: PublicationContext | None,
) -> str:
    available = _resolve_sources(block.get("sources"), sources) or sources
    paragraphs = _object_list(block.get("paragraphs") or block.get("items"))
    paragraph_html = []
    for paragraph in paragraphs:
        text = _text(paragraph, "text") or _text(paragraph, "content")
        refs = _first_present(paragraph, "source_ids", "citations", "sources")
        citations = (
            context.cite(refs, available, token=paragraph)
            if context
            else _render_source_links(refs, available)
        )
        paragraph_html.append(f"<p>{html.escape(text)}{citations}</p>")
    answer = _text(block, "answer") or _block_content(block)
    answer_html = "".join(paragraph_html) if paragraph_html else _markdown_to_html(answer)
    key_points = _string_list(block.get("key_points") or block.get("highlights"))
    points_html = (
        "<h3>Key points</h3><ul>"
        + "".join(f"<li>{html.escape(point)}</li>" for point in key_points)
        + "</ul>"
        if key_points
        else ""
    )
    description = _text(block, "description")
    block_refs = _first_present(block, "source_ids", "citations")
    sources_html = (
        context.cite(block_refs, available, token=block)
        if context
        else _render_source_links(block_refs, available)
    )
    return (
        '<section class="block block-research_answer">'
        f"{context.heading(block, _block_title(block)) if context else _heading(_block_title(block))}"
        f"{f'<p class="block-description">{html.escape(description)}</p>' if description else ''}"
        f"{answer_html}{points_html}{sources_html}"
        f"{child_html}</section>"
    )


def _confidence_text(value: object) -> str:
    if isinstance(value, (int, float)):
        percent = value * 100 if 0 <= value <= 1 else value
        return f"{percent:g}%"
    return _scalar_text(value)


def _render_evidence_report(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]],
    child_html: str,
    context: PublicationContext | None,
) -> str:
    available = _resolve_sources(block.get("sources"), sources) or sources
    claims = _object_list(
        block.get("claims") or block.get("items") or block.get("cards") or block.get("data")
    )
    cards = []
    for index, claim in enumerate(claims, start=1):
        label = _text(claim, "label") or _text(claim, "category") or "Claim"
        title = _text(claim, "title") or _text(claim, "claim") or f"Claim {index}"
        summary = (
            _text(claim, "content")
            or _text(claim, "summary")
            or (_text(claim, "claim") if _text(claim, "title") else "")
        )
        evidence_text = _text(claim, "evidence")
        verdict = _text(claim, "verdict")
        confidence = _confidence_text(claim.get("confidence", claim.get("score")))
        snippets = _object_list(claim.get("evidence") or claim.get("snippets"))
        evidence_html = "".join(
            "<blockquote>"
            f"{html.escape(_text(snippet, 'text') or _text(snippet, 'quote') or _text(snippet, 'content'))}"
            f"{f'<footer>{html.escape(_scalar_text(snippet.get("source") or snippet.get("url")))}</footer>' if snippet.get('source') or snippet.get('url') else ''}"
            "</blockquote>"
            for snippet in snippets
        )
        refs = _first_present(claim, "source_ids", "citations", "sources")
        cards.append(
            '<article class="claim-card">'
            f'<p class="eyebrow">{html.escape(label)}</p><h3>{html.escape(title)}</h3>'
            f"{f'<p>{html.escape(summary)}</p>' if summary else ''}"
            f"{f'<div class="claim-evidence"><strong>Evidence</strong>{_markdown_to_html(evidence_text)}</div>' if evidence_text else ''}"
            f"{f'<p class="claim-verdict"><strong>Verdict:</strong> {html.escape(verdict)}</p>' if verdict else ''}"
            f"{f'<p class="confidence">Confidence: {html.escape(confidence)}</p>' if confidence else ''}"
            f"{evidence_html}"
            f"{context.cite(refs, available, token=claim) if context else _render_source_links(refs, available)}"
            "</article>"
        )
    caveats = _render_named_list("Caveats", block.get("caveats"))
    contradictions = _render_named_list("Contradictions", block.get("contradictions"))
    description = _text(block, "description")
    return (
        f'<section class="block block-{html.escape(str(block.get("type") or "evidence_report"))}">'
        f"{context.heading(block, _block_title(block)) if context else _heading(_block_title(block))}"
        f"{f'<p class="block-description">{html.escape(description)}</p>' if description else ''}"
        f'<div class="claim-grid">{"".join(cards)}</div>'
        f"{caveats}{contradictions}{child_html}</section>"
    )


def _render_named_list(title: str, value: object) -> str:
    items = _string_list(value)
    if not items:
        return ""
    return (
        f'<section class="semantic-list"><h3>{html.escape(title)}</h3><ul>'
        + "".join(f"<li>{html.escape(item)}</li>" for item in items)
        + "</ul></section>"
    )


def _render_incident(block: dict[str, Any], *, child_html: str, heading: str) -> str:
    is_checklist = block.get("type") in {"checklist", "incident_checklist"}
    entries = _object_list(
        (None if is_checklist else block.get("items"))
        or block.get("entries")
        or block.get("timeline")
        or block.get("data")
    )
    timeline = []
    for index, entry in enumerate(entries, start=1):
        marker = (
            _scalar_text(entry.get("time"))
            or _scalar_text(entry.get("timestamp"))
            or _scalar_text(entry.get("step"))
            or str(index)
        )
        title = _block_title(entry) or f"Entry {index}"
        content = _text(entry, "content") or _text(entry, "description")
        metadata = [
            f"{label}: {_scalar_text(entry.get(key))}"
            for label, key in (
                ("Status", "status"),
                ("Severity", "severity"),
                ("Owner", "owner"),
                ("Duration", "duration"),
            )
            if _scalar_text(entry.get(key))
        ]
        timeline.append(
            f"<li><span>{html.escape(marker)}</span><div><strong>{html.escape(title)}</strong>"
            f"{_markdown_to_html(content)}"
            f"{f'<p class="incident-meta">{html.escape(" · ".join(metadata))}</p>' if metadata else ''}"
            "</div></li>"
        )
    checklist = _object_list(
        block.get("checklist")
        or block.get("remediation")
        or block.get("actions")
        or (block.get("items") if is_checklist else None)
    )
    checklist_items = []
    for index, item in enumerate(checklist, start=1):
        title = (
            _block_title(item)
            or _text(item, "action")
            or _text(item, "text")
            or f"Checklist item {index}"
        )
        done = (
            item.get("done") is True or item.get("checked") is True or item.get("status") == "done"
        )
        metadata = [
            f"{label}: {_scalar_text(item.get(key))}"
            for label, key in (("Owner", "owner"), ("Status", "status"))
            if _scalar_text(item.get(key))
        ]
        checklist_items.append(
            f'<li><span class="checkmark" role="checkbox" aria-disabled="true" '
            f'aria-label="{html.escape(title)}" aria-checked="{str(done).lower()}">'
            f"{'✓' if done else '○'}</span> {html.escape(title)}"
            f"{f'<small>{html.escape(" · ".join(metadata))}</small>' if metadata else ''}</li>"
        )
    pills = [
        f"{label}: {_scalar_text(block.get(key))}"
        for label, key in (("Severity", "severity"), ("Status", "status"), ("Owner", "owner"))
        if _scalar_text(block.get(key))
    ]
    description = _text(block, "description")
    return (
        '<section class="block block-incident">'
        f"{_eyebrow(block)}{heading}"
        f"{f'<p>{html.escape(description)}</p>' if description else ''}"
        f"{f'<p class="incident-pills">{html.escape(" · ".join(pills))}</p>' if pills else ''}"
        f"{f'<ol class="incident-timeline">{"".join(timeline)}</ol>' if timeline else ''}"
        f"{f'<section class="incident-checklist"><h3>{html.escape(_text(block, "checklist_title") or "Remediation checklist")}</h3><ul>{"".join(checklist_items)}</ul></section>' if checklist_items else ''}"
        f"{child_html}</section>"
    )


def _render_item_container(
    block: dict[str, Any],
    *,
    block_type: str,
    sources: list[dict[str, Any]],
    child_html: str,
    context: PublicationContext | None,
) -> str:
    items = _object_list(block.get("items"))
    rendered_items = []
    for index, item in enumerate(items, start=1):
        item_block = dict(item)
        item_block["_citation_token"] = item
        if block_type == "gallery":
            item_block.setdefault("type", "figure")
        else:
            item_block.setdefault("type", "section")
        label = _block_title(item_block) or f"Item {index}"
        summary = _text(item_block, "summary") or _text(item_block, "dek")
        # The item's title moves to the replacement heading below, and its link with it.
        link = (
            item_block.pop("link", None)
            if item_block.get("type") in {"section", "section_header"}
            else None
        )
        for key in ("title", "label", "name", "summary", "dek"):
            item_block.pop(key, None)
        rendered = _render_block(item_block, sources=sources, context=context)
        if block_type == "accordion":
            open_attribute = " open" if context and context.render_target == "pdf" else ""
            # A summary is the disclosure's own control and cannot hold a link: it leads the body.
            anchor = _section_link_html(link)
            link_row = f'<p class="section-link-row">{anchor}</p>' if anchor else ""
            rendered_items.append(
                f'<details class="container-item accordion-item"{open_attribute}>'
                f"<summary><span>{html.escape(label)}</span>"
                f"{f'<small>{html.escape(summary)}</small>' if summary else ''}</summary>"
                f"{link_row}{rendered}</details>"
            )
        else:
            heading = _with_section_link(f"<h3>{html.escape(label)}</h3>", link)
            rendered_items.append(f'<section class="container-item">{heading}{rendered}</section>')
    return (
        f'<section class="block block-{html.escape(block_type)}">'
        f"{context.heading(block, _block_title(block)) if context else _heading(_block_title(block))}"
        f"{_markdown_to_html(_block_content(block))}"
        f"{''.join(rendered_items)}{child_html}</section>"
    )


def _render_link(block: dict[str, Any], *, child_html: str, heading: str) -> str:
    url = _safe_href(_text(block, "href") or _text(block, "url"))
    title = _block_title(block) or url or "Link"
    description = _text(block, "description") or _block_content(block)
    site = _text(block, "site") or _text(block, "domain")
    link_heading = (
        f'<a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>'
        if url
        else html.escape(title)
    )
    return (
        '<section class="block block-link">'
        f"{heading if heading else f'<h2>{link_heading}</h2>'}"
        f"{f'<p class="link-target">{link_heading}</p>' if heading else ''}"
        f"{f'<p class="link-site">{html.escape(site)}</p>' if site else ''}"
        f"{_markdown_to_html(description)}{child_html}</section>"
    )


def _render_figure(
    block: dict[str, Any],
    *,
    child_html: str,
    heading: str,
    number: int | None,
    context: PublicationContext | None,
) -> str:
    source = _text(block, "src") or _text(block, "url")
    alt = _text(block, "alt") or _block_title(block)
    caption = _text(block, "caption") or _text(block, "description")
    source_label = _text(block, "source") or _text(block, "source_label")
    credit = _text(block, "credit")
    source_url = _safe_href(_text(block, "source_url"))
    timestamp = _text(block, "observed_at") or _text(block, "timestamp")
    caption_label = f"Figure {number}." if number is not None else ""
    caption_spacing = " " if caption_label and caption else ""
    reference = media_reference(block, context.assets) if context else None
    resolved = (
        context.media_resolver(reference, context.render_target)
        if context and context.media_resolver and reference
        else None
    )
    safe_source = _safe_resolved_media(resolved) or _safe_image_src(source)
    image = (
        f'<img src="{html.escape(safe_source, quote=True)}" alt="{html.escape(alt, quote=True)}">'
        if safe_source
        else ""
    )
    external_link = (
        f'<p><a href="{html.escape(_safe_href(source), quote=True)}">Open figure</a></p>'
        if _safe_href(source)
        else ""
    )
    source_text = html.escape(source_label or credit or source_url)
    source_html = (
        f'<a href="{html.escape(source_url, quote=True)}">{source_text}</a>'
        if source_url
        else source_text
    )
    if source_html:
        source_line = (
            f'<p class="figure-source">{"Zdroj" if _document_locale(context).startswith("cs") else "Source"}: '
            f"{source_html}{f' · {html.escape(timestamp)}' if timestamp else ''}</p>"
        )
    elif timestamp:
        source_line = f'<p class="figure-source">{"Aktualizováno" if _document_locale(context).startswith("cs") else "Updated"}: {html.escape(timestamp)}</p>'
    else:
        source_line = ""
    return (
        '<figure class="block block-figure">'
        f"{heading}{image}{external_link}"
        f"{f'<figcaption><strong>{caption_label}</strong>{caption_spacing}{html.escape(caption)}</figcaption>' if caption or caption_label else ''}"
        f"{source_line}"
        f"{child_html}</figure>"
    )


def _render_video(
    block: dict[str, Any], *, heading: str, context: PublicationContext | None
) -> str:
    """Exports never embed a player: the thumbnail, if given, and a link to the video."""
    language = context.language if context else None
    source = parse_video_source(block.get("video"))
    start = block.get("start")
    # An explicit 0 plays from the beginning even when the URL has a t=.
    start = start if type(start) is int and start >= 0 else None
    if source is None:
        body = f'<p class="action-note">{html.escape(video_empty_note(language))}</p>'
    else:
        url = html.escape(source.watch_url(start), quote=True)
        body = (
            f"{_render_card_media(block, context=context)}"
            f'<p class="video-link"><a href="{url}">'
            f"{html.escape(video_link_label(source, language))}</a>"
            f' <span class="video-url">{url}</span></p>'
        )
    caption = block.get("caption")
    caption_html = (
        _markdown_to_html(caption) if isinstance(caption, str) and caption.strip() else ""
    )
    return f'<section class="block block-video">{heading}{body}{caption_html}</section>'


def _render_step_timer(
    block: dict[str, Any], *, heading: str, context: PublicationContext | None
) -> str:
    """Exports cannot run a timer: the steps as a numbered list with times and targets."""
    text = describe_step_timer(block, context.language if context else None)
    items = [
        f"<li><span>{index}</span><div><strong>{html.escape(line.label)}</strong>"
        f"<small>{html.escape(line.meta)}</small>"
        f"{_markdown_to_html(line.sub) if line.sub else ''}</div></li>"
        for index, line in enumerate(text.lines, start=1)
    ]
    total_html = (
        f'<p class="step-timer-total">{html.escape(text.total_label)} {html.escape(text.total)}</p>'
        if text.total
        else ""
    )
    summary_html = (
        f'<p class="step-timer-summary">{html.escape(text.summary)}</p>' if text.summary else ""
    )
    return (
        '<section class="block block-timeline block-steps block-step-timer">'
        f"{heading}{summary_html}<ol>{''.join(items)}</ol>{total_html}</section>"
    )


_PROPOSAL_COPY = {
    "en": {
        "action": "Action",
        "when": "When",
        "result": "Result",
        "auto": "Runs now",
        "ask": "After your OK",
        "off": "Not selected",
        "pending": "Pending",
        "done": "Done",
        "failed": "Failed",
        "waiting": "Waiting",
    },
    "cs": {
        "action": "Akce",
        "when": "Kdy",
        "result": "Výsledek",
        "auto": "Proběhne hned",
        "ask": "Po tvém potvrzení",
        "off": "Nevybráno",
        "pending": "Čeká na spuštění",
        "done": "Hotovo",
        "failed": "Selhalo",
        "waiting": "Čeká",
    },
}


def _render_proposal(
    block: dict[str, Any], *, heading: str, context: PublicationContext | None
) -> str:
    """Exports cannot apply a proposal: its rows as a table, grouped, with mode and result."""
    copy = _PROPOSAL_COPY[_localized(context, "en", "cs")]
    description = _text(block, "description")
    intro = f"<p>{html.escape(description)}</p>" if description else ""
    rows = block.get("rows")
    if not isinstance(rows, list):
        return (
            f'<section class="block block-proposal">{heading}{intro}'
            f"{_action_note(block.get('apply'), context)}</section>"
        )
    rows = [row for row in rows if isinstance(row, dict)]
    if not rows:
        return (
            f'<section class="block block-proposal">{heading}{intro}'
            f"{_render_empty_state(block.get('empty'), context)}</section>"
        )
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        group = row.get("group")
        groups.setdefault(group if isinstance(group, str) else "", []).append(row)
    body = ""
    for group, members in groups.items():
        if group:
            body += f'<tr class="proposal-group"><th colspan="3">{html.escape(group)}</th></tr>'
        for row in members:
            meta = _text(row, "meta")
            title = f"<strong>{html.escape(_text(row, 'title'))}</strong>"
            if meta:
                title += f"<br><small>{html.escape(meta)}</small>"
            when = (
                copy["off"]
                if row.get("selected") is False
                else copy["auto" if row.get("mode") == "auto" else "ask"]
            )
            result = row.get("result")
            outcome = copy[result] if result in {"pending", "done", "failed", "waiting"} else ""
            reason = _text(row, "reason")
            if reason:
                outcome = f"{outcome}: {reason}" if outcome else reason
            body += (
                f"<tr><td>{title}</td><td>{html.escape(when)}</td>"
                f"<td>{html.escape(outcome) if outcome else '–'}</td></tr>"
            )
    return (
        f'<section class="block block-proposal">{heading}{intro}<table>'
        f"<thead><tr><th>{copy['action']}</th><th>{copy['when']}</th>"
        f"<th>{copy['result']}</th></tr></thead><tbody>{body}</tbody></table></section>"
    )


def _eyebrow(block: dict[str, Any]) -> str:
    eyebrow = _text(block, "eyebrow")
    return f'<p class="eyebrow">{html.escape(eyebrow)}</p>' if eyebrow else ""


def _render_badges(values: object) -> str:
    if not isinstance(values, list):
        return ""
    badges = ""
    for value in values:
        if isinstance(value, str) and value.strip():
            badges += f'<span class="tone-neutral">{html.escape(value)}</span>'
        elif isinstance(value, dict):
            label = value.get("label")
            tone = _class_token(value.get("tone"), fallback="neutral")
            if isinstance(label, str) and label.strip():
                badges += f'<span class="tone-{tone}">{html.escape(label)}</span>'
    return f'<p class="badges">{badges}</p>' if badges else ""


_TYPE_GLYPHS = {
    "dashboard": '<rect x="4" y="4" width="7" height="7" rx="1"/><rect x="13" y="4" '
    'width="7" height="7" rx="1"/><rect x="4" y="13" width="7" height="7" rx="1"/>'
    '<rect x="13" y="13" width="7" height="7" rx="1"/>',
    "": '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/>',
}


def _render_viewer_identity(value: object, context: PublicationContext | None = None) -> str:
    if not isinstance(value, dict):
        return ""
    label = value.get("label")
    icon = value.get("icon")
    label_text = label if isinstance(label, str) else ""
    icon_name = icon.get("name") if isinstance(icon, dict) else None
    icon_alt = icon.get("alt") if isinstance(icon, dict) else None
    symbol = icon_symbol(icon_name)
    icon_key = icon.get("key") if isinstance(icon, dict) else None
    # An image icon resolves through the same authorized media path as figures.
    reference = (
        media_reference({"media": {"key": icon_key}}, context.assets)
        if context and isinstance(icon_key, str)
        else None
    )
    resolved = (
        context.media_resolver(reference, context.render_target)
        if context and context.media_resolver and reference
        else None
    )
    image_src = _safe_resolved_media(resolved)
    image_icon = isinstance(icon_key, str)
    if not label_text and not symbol and not image_icon:
        return ""
    accessible_name = str(label_text or icon_alt)
    if image_icon:
        # The slot always holds 24x24. The type glyph shows when no image resolved
        # or when _IDENTITY_IMAGE_FALLBACK hides an image that failed to load.
        glyph = _TYPE_GLYPHS.get(context.presentation if context else "", _TYPE_GLYPHS[""])
        image_html = (
            f'<img class="viewer-identity-image" src="{html.escape(image_src, quote=True)}" '
            'width="24" height="24" alt="">'
            if image_src
            else ""
        )
        icon_html = (
            '<span class="viewer-identity-slot" aria-hidden="true">'
            f'{image_html}<svg class="viewer-identity-type" viewBox="0 0 24 24">{glyph}</svg></span>'
        )
    else:
        icon_html = (
            f'<span class="viewer-identity-icon" aria-hidden="true">{html.escape(symbol)}</span>'
            if symbol
            else ""
        )
    label_html = f"<span>{html.escape(label_text)}</span>" if label_text else ""
    return (
        f'<p class="viewer-identity" aria-label="{html.escape(accessible_name, quote=True)}">'
        f"{icon_html}{label_html}</p>"
    )


def _render_dashboard_items(block: dict[str, Any]) -> str:
    values: list[Any] = []
    # The first list that holds an item: an empty `metrics` does not hide populated `items`.
    for key in ("metrics", "items", "cards", "data"):
        candidate_values = block.get(key)
        if isinstance(candidate_values, list) and any(
            isinstance(item, dict) for item in candidate_values
        ):
            values = candidate_values
            break
    cards = []
    for index, value in enumerate(values, start=1):
        if not isinstance(value, dict):
            continue
        label = (
            _text(value, "label")
            or _text(value, "title")
            or _text(value, "name")
            or f"Metric {index}"
        )
        metric_value = _scalar_text(value.get("value", value.get("current", value.get("count"))))
        unit = _scalar_text(value.get("unit"))
        delta = _scalar_text(value.get("delta")) or _scalar_text(value.get("trend"))
        status = _scalar_text(value.get("status"))
        description = (
            _text(value, "description")
            or _text(value, "explanation")
            or _text(value, "summary")
            or _text(value, "dek")
        )
        detail_parts = [part for part in (status, delta) if part]
        drilldown = value.get("drilldown")
        drilldown_html = ""
        if isinstance(drilldown, list):
            drilldown_items = "".join(
                f"<li>{html.escape(_scalar_text(item))}</li>"
                for item in drilldown
                if _scalar_text(item)
            )
            drilldown_html = f"<ul>{drilldown_items}</ul>" if drilldown_items else ""
        cards.append(
            '<article class="dashboard-item">'
            f"<h3>{html.escape(label)}</h3>"
            f'<p class="dashboard-value">{html.escape(metric_value)}'
            f"{f'<span>{html.escape(unit)}</span>' if unit else ''}</p>"
            f"{f'<p class="dashboard-meta">{html.escape(" · ".join(detail_parts))}</p>' if detail_parts else ''}"
            f"{f'<p>{html.escape(description)}</p>' if description else ''}"
            f"{drilldown_html}</article>"
        )
    return f'<div class="dashboard-grid">{"".join(cards)}</div>' if cards else ""


def _render_children(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]],
    context: PublicationContext | None,
) -> str:
    blocks = _child_blocks(block)
    if not blocks:
        return ""
    if context is None:
        return "".join(_render_block(child, sources=sources) for child in blocks)
    width = context.block_width
    rendered: list[str] = []
    try:
        for child, child_width in zip(
            blocks,
            _child_widths(block, blocks, width, context.presentation == "pulse"),
            strict=True,
        ):
            context.block_width = child_width
            rendered.append(_render_block(child, sources=sources, context=context))
    finally:
        context.block_width = width
    return "".join(rendered)


def _resolve_sources(
    source_values: object, available_sources: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    values = source_values if isinstance(source_values, list) else [source_values]
    if source_values is None:
        return []
    by_id: dict[str, dict[str, Any]] = {}
    for available_source in available_sources:
        for key in ("id", "key", "citation_id", "title", "name", "url", "href"):
            value = available_source.get(key)
            if value is not None:
                by_id[str(value).strip()] = available_source
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for value in values:
        source: dict[str, Any] | None = None
        if isinstance(value, dict):
            reference = value.get("source_id") or value.get("sourceId") or value.get("ref")
            normalized_reference = str(reference).strip() if reference is not None else ""
            if normalized_reference in by_id:
                source = dict(by_id[normalized_reference])
                label = _text(value, "label")
                if label:
                    source["title"] = label
            else:
                source = value
        elif str(value).strip() in by_id:
            source = by_id[str(value).strip()]
        if source is not None:
            identity = _source_identity(source)
            if identity not in seen:
                seen.add(identity)
                resolved.append(source)
    return resolved


def _render_sources(sources: list[dict[str, Any]]) -> str:
    items = []
    for index, source in enumerate(sources, start=1):
        title = (
            _text(source, "title")
            or _text(source, "label")
            or _text(source, "name")
            or f"Source {index}"
        )
        url = _text(source, "url") or _text(source, "href")
        citation = (
            _text(source, "citation")
            or _text(source, "snippet")
            or _text(source, "description")
            or _text(source, "publisher")
        )
        safe_title = html.escape(title)
        if url.lower().startswith(_ALLOWED_HREF_PROTOCOLS):
            heading = f'<a href="{html.escape(url, quote=True)}">{safe_title}</a>'
        else:
            heading = safe_title
        citation_html = f"<p>{html.escape(citation)}</p>" if citation else ""
        items.append(f"<li><strong>{heading}</strong>{citation_html}</li>")
    return (
        f'<ol class="source-list">{"".join(items)}</ol>' if items else "<p>No sources provided.</p>"
    )


def _raw_tag_text(processor: Any, m: re.Match[str]) -> str:
    """Return a matched raw tag with earlier inline placeholders and escapes as plain text."""
    return cast(
        str, processor.md.treeprocessors["unescape"].unescape(processor.unescape(m.group(0)))
    )


class _InlineHtmlTag(InlineProcessor):  # type: ignore[misc]
    """Stash an allowlisted raw tag rebuilt without attributes other than an abbr title."""

    def handleMatch(self, m: re.Match[str], data: str) -> tuple[str, int, int]:
        if m.group(1):
            markup = f"</{m.group(1).lower()}>"
        else:
            tag = m.group(2).lower()
            markup = f"<{tag}>"
            if tag == "abbr":
                element = BeautifulSoup(_raw_tag_text(self, m), "html.parser").find("abbr")
                title = element.get("title") if isinstance(element, Tag) else None
                if title:
                    markup = f'<abbr title="{html.escape(str(title), quote=True)}">'
        return self.md.htmlStash.store(markup), m.start(0), m.end(0)


class _RawHtmlText(InlineProcessor):  # type: ignore[misc]
    """Stash any other raw tag as escaped text that later Markdown patterns cannot change."""

    def handleMatch(self, m: re.Match[str], data: str) -> tuple[str, int, int]:
        return self.md.htmlStash.store(html.escape(_raw_tag_text(self, m))), m.start(0), m.end(0)


def _markdown_to_html(value: str) -> str:
    md = markdown.Markdown(extensions=["extra", "sane_lists", "tables"], output_format="html5")
    # Raw HTML stays text except the allowlisted inline tags, as in ui/src/lib/markdown.ts.
    # Other tags become opaque text after code spans and before links can read their attributes;
    # allowlisted tags are rebuilt after links, so link titles never hold a rebuilt tag.
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.register(_RawHtmlText(_RAW_HTML_TEXT_RE, md), "html_text", 175)
    md.inlinePatterns.register(_InlineHtmlTag(_INLINE_HTML_TAG_RE, md), "html", 90)
    return sanitize_html(md.convert(value))


def _inline_markdown_to_html(value: object) -> str:
    """A one-line value as inline Markdown (links, emphasis), like the web viewer's facts."""
    text = str(value)
    # A line break could start block syntax that consumes text (a reference
    # definition), and text without Markdown syntax needs no parser: both stay literal.
    if "\n" in text or "\r" in text or not re.search(r"[*_`\[<~]", text):
        return html.escape(text)
    rendered = _markdown_to_html(text).strip()
    if rendered.startswith("<p>") and rendered.endswith("</p>") and rendered.count("<p>") == 1:
        return rendered[3:-4]
    # Block syntax (a list, a heading) is not inline: keep the text as written.
    return html.escape(text)


def _markdown_with_publication_heading(
    value: str,
    block: dict[str, Any],
    context: PublicationContext,
) -> str:
    rendered = _markdown_to_html(value)
    anchor = context.heading_ids.get(id(block))
    if not anchor:
        return rendered
    soup = BeautifulSoup(rendered, "html.parser")
    headings = soup.find_all(re.compile(r"^h[1-4]$"))
    explicit_title = bool(_block_title(block))
    nested = dict(context.markdown_headings.get(id(block), []))
    for index, heading in enumerate(headings):
        if not explicit_title and index == 0:
            heading.name = f"h{context.heading_level(block)}"
            heading["id"] = anchor
            heading["tabindex"] = "-1"
            continue
        entry = nested.get(index)
        if entry is not None:
            heading.name = f"h{entry.level}"
            heading["id"] = entry.anchor
            heading["tabindex"] = "-1"
    return str(soup)


def sanitize_html(value: str) -> str:
    """Sanitize HTML using already-declared BeautifulSoup dependency."""

    soup = BeautifulSoup(value, "html.parser")
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    for tag in list(soup.find_all(True)):
        if tag.name not in _ALLOWED_TAGS:
            tag.unwrap()
            continue
        allowed = set(_ALLOWED_ATTRS.get(tag.name, set())) | set(_ALLOWED_ATTRS.get("*", set()))
        for attr in list(tag.attrs):
            if attr.lower() not in allowed:
                del tag.attrs[attr]
                continue
            attr_value = tag.attrs.get(attr)
            attr_name = attr.lower()
            if attr_name == "href":
                text_value = str(attr_value or "").strip().lower()
                if not text_value.startswith(_ALLOWED_HREF_PROTOCOLS):
                    del tag.attrs[attr]
            elif attr_name == "src":
                text_value = str(attr_value or "").strip().lower()
                if not text_value.startswith(_ALLOWED_SRC_PROTOCOLS):
                    del tag.attrs[attr]
    return str(soup)


def _render_key_values(block: dict[str, Any]) -> str:
    ignored = {
        "type",
        "title",
        "subtitle",
        "description",
        "eyebrow",
        "badges",
        "blocks",
        "children",
        "items",
        "tone",
        "content",
        "text",
        "body",
    }
    rows = []
    for key, value in block.items():
        if key in ignored or isinstance(value, (dict, list)):
            continue
        rows.append(
            f"<tr><th>{html.escape(str(key).replace('_', ' '))}</th><td>{html.escape(str(value))}</td></tr>"
        )
    return f"<table>{''.join(rows)}</table>" if rows else ""


# Mirrors ACTION_CARD_CONTENT in ui/src/lib/components/rich/block-helpers.ts.
_ACTION_CARD_CONTENT = (
    "title",
    "label",
    "name",
    "heading",
    "eyebrow",
    "summary",
    "dek",
    "description",
    "content",
    "text",
    "body",
    "href",
    "icon",
    "emoji",
    "media",
    "blocks",
    "children",
    "citations",
    "source_ids",
    "sources",
)


def _is_bare_action(block: dict[str, Any]) -> bool:
    """An `action` block that is only its button, with no heading, text, media or children."""
    return isinstance(block.get("run"), str) and all(
        block.get(key) in (None, "") for key in _ACTION_CARD_CONTENT
    )


def _static_run_action(
    block: dict[str, Any],
    *,
    content: str,
    child_html: str,
    context: PublicationContext | None,
) -> tuple[dict[str, Any], str, str]:
    """Describe a published live action, which static output cannot run."""
    definition = context.actions.get(block["run"]) if context else None
    definition = definition if isinstance(definition, dict) else {}
    label = _text(definition, "label")
    if label and not _text(block, "dek") and _block_title(block) != label:
        block = {**block, "dek": label}
    note = '<p class="action-note">Available in the live document.</p>'
    return block, content or _text(definition, "description"), note + child_html


def _render_table_image(
    value: object,
    column: dict[str, Any],
    context: PublicationContext | None,
    *,
    class_name: str = "table-image",
) -> str:
    """Embed an image cell only through the authorized manifest and media resolver."""
    images = column.get("images")
    if context is None or context.media_resolver is None or not isinstance(images, list):
        return ""
    for image in images:
        if not isinstance(image, dict) or not isinstance(image.get("key"), str):
            continue
        entry = context.media_manifest.get(image["key"])
        if not isinstance(entry, dict) or entry.get("artifact_ref") != value:
            continue
        reference = media_reference({"media": image}, [])
        resolved = context.media_resolver(reference, context.render_target) if reference else None
        source = _safe_resolved_media(resolved)
        if not source:
            return ""
        alt = _scalar_text(image.get("alt")) or _scalar_text(column.get("label")) or "Image"
        if class_name == "rich-item-source-image" and _EMBEDDED_RASTER.fullmatch(source):
            # A source's icon repeats on every row: embedded once per document, it keeps
            # a long board's static copy within the PDF's input limit.
            known = source in context.repeated_media
            media_class = context.repeated_media.setdefault(
                source, f"rich-media-{len(context.repeated_media) + 1}"
            )
            rule = (
                ""
                if known
                else f'<style>.{media_class} {{ background-image: url("{source}"); }}</style>'
            )
            return (
                f'{rule}<span class="{class_name} {media_class}" role="img" '
                f'aria-label="{html.escape(alt, quote=True)}"></span>'
            )
        return (
            f'<img class="{class_name}" src="{html.escape(source, quote=True)}" '
            f'alt="{html.escape(alt, quote=True)}" loading="eager" decoding="sync">'
        )
    return ""


_EMBEDDED_RASTER = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+")


# Lucide "inbox", stroked with explicit attributes: WeasyPrint ignores CSS colours in inline SVG.
_EMPTY_STATE_ICON = (
    '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="none" '
    'stroke="#174f7a" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/>'
    '<path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 '
    '16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>'
)
_LIVE_ACTION_NOTE = "Available in the live document."


def _action_note(run: object, context: PublicationContext | None) -> str:
    """Static output cannot run an action: name it and say where it works."""

    definition = context.actions.get(run) if context and isinstance(run, str) else None
    label = _text(definition, "label") if isinstance(definition, dict) else ""
    text = f"{label} · {_LIVE_ACTION_NOTE}" if label else _LIVE_ACTION_NOTE
    return f'<p class="action-note">{html.escape(text)}</p>'


def _render_empty_state(empty: object, context: PublicationContext | None) -> str:
    """What a block shows instead of nothing: the author's `empty` text or a neutral line."""

    spec = empty if isinstance(empty, dict) else {}
    title, body = _text(spec, "title"), _text(spec, "body")
    if not title and not body:
        title = _localized(context, "Nothing here yet", "Zatím tu nic není")
    note = _action_note(spec["run"], context) if "run" in spec else ""
    return (
        '<div class="empty-state" role="status">'
        f'<span class="empty-state-icon">{_EMPTY_STATE_ICON}</span>'
        f'<div class="empty-state-text">{f"<strong>{html.escape(title)}</strong>" if title else ""}'
        f"{f'<p>{html.escape(body)}</p>' if body else ''}{note}</div></div>"
    )


def _render_focus_callout(
    block: dict[str, Any],
    *,
    heading: str,
    body: str,
    icon: str,
    context: PublicationContext | None,
    child_html: str,
) -> str:
    """The single "what needs me" strip: an icon tile, a title, one line and its action."""

    if block.get("deadline"):
        label = "Rozhodnout do" if _document_locale(context).startswith("cs") else "Decision by"
        heading = (
            f'<strong class="deadline">{label} <time>{html.escape(_text(block, "deadline"))}</time></strong>'
            + heading
        )
    named = _class_token(block.get("tone"), fallback="info")
    tone = TONE_ALIASES.get(named, named)
    tone = tone if tone in _METRIC_TONES else "info"
    locale = _document_locale(context)
    spoken = tone_label(tone, locale)
    spoken_html = (
        f'<span class="sr-only" lang="{html.escape(spoken[0])}">{html.escape(spoken[1])}</span>'
        if spoken
        else ""
    )
    tile = (
        f'<span class="focus-tile"><span aria-hidden="true">{html.escape(icon)}</span>{spoken_html}</span>'
        if icon
        else f'<span class="focus-tile">{_tone_marker(tone, locale)}</span>'
    )
    if block.get("deadline") and not icon:
        tile = (
            '<span class="focus-tile"><svg aria-hidden="true" width="22" height="22" '
            'viewBox="0 0 24 24" fill="none" stroke="#146598" stroke-width="2" '
            'stroke-linecap="round"><circle cx="12" cy="12" r="10"/>'
            f'<path d="M12 6v6l4 2"/></svg>{spoken_html}</span>'
        )
    note = _action_note(block["run"], context) if "run" in block else ""
    return (
        f'<section class="block block-callout card-variant-focus tone-{tone}">'
        f'{tile}<div class="focus-text">{heading}{body}{note}</div>{child_html}</section>'
    )


def _layout_cell(cell: object, column: Mapping[str, Any], number_format: NumberFormat) -> str:
    """One value as escaped text, formatted by its column the way the table formats it."""

    formatted = format_column_value(cell, dict(column), number_format)
    if formatted is not None:
        return html.escape(formatted)
    if isinstance(cell, dict) and "type" in cell:
        return html.escape(_text(cell, "label") or _scalar_text(cell.get("value")))
    return html.escape(_scalar_text(cell))


def _render_table_layout(
    block: dict[str, Any],
    rows: list[Any],
    *,
    layout: str,
    number_format: NumberFormat,
    context: PublicationContext | None,
) -> str:
    """Picture cards or list rows for a data_table, matching the web viewer's DataTableCards."""

    columns = column_definitions(block)
    keys = [str(column["key"]) for column in columns]
    plan = card_plan({**block, "layout": layout}, columns)
    locale = _document_locale(context)
    # Columns with no part of their own stay available, as the viewer's "More details".
    played = {
        id(column)
        for column in (
            plan.image,
            plan.title,
            plan.subtitle,
            plan.status,
            plan.trailing,
            *plan.chips,
        )
        if column is not None
    }
    details = (
        [
            column
            for column in columns
            if id(column) not in played and column.get("format") != "image"
        ]
        if layout == "cards"
        else []
    )

    # An expandable row opens on the columns with no part of their own, as the viewer's
    # expansion: all of them in order, or the ones detail_columns names, in its order.
    open_keys = block.get("detail_columns")
    extra_columns = (
        [
            column
            for column in (
                [column for key in open_keys for column in columns if column["key"] == key]
                if isinstance(open_keys, list)
                else columns
            )
            if id(column) not in played and column.get("format") != "image"
        ]
        if plan.expandable
        else []
    )

    def cell_of(record: dict[str, Any], column: Mapping[str, Any] | None) -> str:
        return _layout_cell(record.get(column["key"]), column, number_format) if column else ""

    items = []
    for row in rows:
        if not isinstance(row, (dict, list)):
            continue  # The viewer drops null and scalar rows, so there is no blank card.
        record = row if isinstance(row, dict) else dict(zip(keys, row, strict=False))
        # Exactly as the viewer's `statusTone`: no trimming or case folding.
        named = _scalar_text(record.get(plan.tone_key))
        tone = TONE_ALIASES.get(named, named)
        tone = tone if tone in _METRIC_TONES else "neutral"
        # A card's badge names its tone; a list row's tile does, so the badge stays quiet.
        spoken = tone_label(tone, locale) if layout == "cards" else None
        spoken_html = (
            f'<span class="sr-only" lang="{html.escape(spoken[0])}"> {html.escape(spoken[1])}</span>'
            if spoken
            else ""
        )
        badge_text = cell_of(record, plan.status)
        badge = (
            f'<span class="table-badge-pill tone-{tone}">{badge_text}{spoken_html}</span>'
            if badge_text
            else ""
        )
        title_text = cell_of(record, plan.title)
        title = f'<strong class="layout-title">{title_text}</strong>'
        subtitle_text = cell_of(record, plan.subtitle)
        subtitle = f'<span class="layout-subtitle">{subtitle_text}</span>' if subtitle_text else ""
        if layout == "list" and plan.expandable:
            kind = _scalar_text(record.get(plan.icon_key)) if plan.icon_key else ""
            label = _scalar_text(record.get(plan.label_key)).strip() if plan.label_key else ""
            tile = (
                _kind_tile(kind, record.get(plan.color_key) if plan.color_key else None, label)
                if plan.icon_key
                else f'<span class="layout-tile tone-{tone}">{_tone_marker(tone, locale) or "<span class=layout-dot></span>"}</span>'
            )
            spoken_tone = tone_label(tone, locale)
            spoken_html = (
                f'<span class="sr-only" lang="{html.escape(spoken_tone[0])}"> {html.escape(spoken_tone[1])}</span>'
                if spoken_tone
                else ""
            )
            chips: list[str] = []
            prose: list[str] = []
            for column in extra_columns:
                cell = record.get(column["key"])
                raw = _scalar_text(cell).strip()
                if not raw:
                    continue
                if is_prose(raw):
                    body = (
                        cell_of(record, column)
                        if column.get("link")
                        else "".join(
                            f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer">{html.escape(part)}</a>'
                            if href
                            else html.escape(part)
                            for part, href in link_parts(raw)
                        )
                    )
                    prose.append(f'<p class="layout-prose">{body}</p>')
                else:
                    chips.append(
                        f"<div><dt>{html.escape(_scalar_text(column.get('label')) or str(column['key']))}</dt>"
                        f"<dd>{cell_of(record, column)}</dd></div>"
                    )
            facts_html = (
                f'<dl class="layout-facts layout-facts-inline">{"".join(chips)}</dl>'
                if chips
                else ""
            )
            opened = " open" if context and context.render_target == "pdf" else ""
            items.append(
                f'<li class="table-list-row table-list-expandable"><details{opened}>'
                f'<summary>{tile}<span class="layout-row-text">{title_text}{spoken_html}</span>{badge}</summary>'
                f'<div class="layout-more">{facts_html}{"".join(prose)}</div></details></li>'
            )
            continue
        if layout == "list":
            marker = _tone_marker(tone, locale) or '<span class="layout-dot"></span>'
            when = cell_of(record, plan.trailing)
            kind_tile = (
                _kind_tile(
                    record.get(plan.icon_key),
                    record.get(plan.color_key) if plan.color_key else None,
                    _scalar_text(record.get(plan.label_key)).strip() if plan.label_key else "",
                )
                if plan.icon_key
                else ""
            )
            tile = kind_tile or f'<span class="layout-tile tone-{tone}">{marker}</span>'
            items.append(
                f'<li class="table-list-row">{tile}'
                f'<div class="layout-text"><span class="layout-line">{title}{badge}</span>{subtitle}</div>'
                f"{f'<span class=layout-when>{when}</span>' if when else ''}</li>"
            )
            continue
        cover = ""
        if plan.image:
            cell = record.get(plan.image["key"])
            image = _render_table_image(
                cell, dict(plan.image), context, class_name="table-card-image"
            )
            if not image and cell not in (None, ""):
                image = '<span class="table-image-missing">Image unavailable</span>'
            on_cover = (
                badge.replace("table-badge-pill", "table-badge-pill on-cover") if badge else ""
            )
            cover = f'<div class="table-card-cover">{image}{on_cover}</div>'
            badge = ""

        def pairs(shown: Sequence[Mapping[str, Any]], record: dict[str, Any] = record) -> str:
            return "".join(
                f"<div><dt>{html.escape(_scalar_text(column.get('label')) or str(column['key']))}</dt>"
                f"<dd>{value}</dd></div>"
                for column in shown
                if (value := cell_of(record, column))
            )

        facts, more = pairs(plan.chips), pairs(details)
        items.append(
            f'<li class="table-card">{cover}<div class="table-card-body">{badge}{title}{subtitle}'
            f"{f'<dl class=layout-facts>{facts}</dl>' if facts else ''}"
            f"{f'<dl class=layout-facts>{more}</dl>' if more else ''}</div></li>"
        )
    css = "table-list" if layout == "list" else "table-cards"
    footer = table_footer(
        columns,
        [
            [
                (row if isinstance(row, dict) else dict(zip(keys, row, strict=False))).get(key)
                for key in keys
            ]
            for row in rows
            if isinstance(row, (dict, list))
        ],
        number_format,
    )
    totals = "".join(
        f"<div><dt>{html.escape(_scalar_text(column.get('label')) or str(column['key']))}</dt>"
        f"<dd>{html.escape(text)}</dd></div>"
        for column, text in zip(columns, footer or [], strict=False)
        if text and column.get("footer")
    )
    totals_html = f"<dl class=layout-totals>{totals}</dl>" if totals else ""
    return f'<ul class="{css}">{"".join(items)}</ul>{totals_html}'


def _data_table_is_empty(block: dict[str, Any]) -> bool:
    """Whether a data_table has no rows to show: the viewer's empty state, or nothing at all.

    Rows that are declared but empty, null or unusable (an evaluated binding that found
    nothing) are empty, as in the viewer; a table with no rows field keeps its legacy
    key/value rendering. Cards and list rows drop null and scalar rows: none left is empty.
    """

    rows = block.get("rows") or block.get("data")
    if (not isinstance(rows, list) or not rows) and ("rows" in block or "data" in block):
        return True
    return (
        block.get("layout") in {"cards", "list"}
        and isinstance(rows, list)
        and not any(isinstance(row, (dict, list)) for row in rows)
    )


def _data_table_is_hidden(block: dict[str, Any]) -> bool:
    """Whether an empty data_table prints nothing at all.

    The author asks for it with `hide_when_empty`. An empty items list with quick capture and no
    `empty` text is the capture box in the viewer, which an export does not have.
    """

    if not _data_table_is_empty(block):
        return False
    item = block.get("item")
    return block.get("hide_when_empty") is True or (
        block.get("layout") == "items"
        and isinstance(item, dict)
        and bool(item.get("capture"))
        and not block.get("empty")
    )


def _localized(context: PublicationContext | None, english: str, czech: str) -> str:
    """Fixed export wording in the document language (from its number format locale)."""

    return czech if _document_locale(context).startswith("cs") else english


def _filter_value_text(block: dict[str, Any], context: PublicationContext | None) -> str:
    return control_value_text(
        str(block.get("type")),
        block.get("value"),
        timezone=context.timezone if context else "UTC",
        locale=_document_locale(context),
    )


def _kind_tile(icon: object, hue: object, label: str = "") -> str:
    """The kind mark of a list heading or row: a named icon in a theme hue, as the viewer's tile."""

    name = _scalar_text(icon).strip().lower().replace("-", "_").replace(" ", "_")
    symbol = RICH_ICON_SYMBOLS.get(name)
    if not symbol:
        return ""
    color = STATIC_HUE_COLORS.get(_scalar_text(hue))
    style = f' style="--kind-hue: {color}"' if color else ""
    spoken = (
        f' role="img" aria-label="{html.escape(label, quote=True)}"'
        if label
        else ' aria-hidden="true"'
    )
    return f'<span class="kind-tile"{style}{spoken}>{symbol}</span>'


def _data_table_heading(block: dict[str, Any], heading: str, *, rows: object) -> str:
    """A data_table heading with its kind icon and row count, when the author asked for them."""

    if not heading or not (block.get("icon") or block.get("count") is True):
        return heading
    shown = [row for row in rows if isinstance(row, (dict, list))] if isinstance(rows, list) else []
    count = f'<span class="table-count">{len(shown)}</span>' if block.get("count") is True else ""
    tile = _kind_tile(block.get("icon"), block.get("color")) if block.get("icon") else ""
    return f'<div class="table-heading">{tile}{heading}{count}</div>'


def _brief_conditions(raw: str, cs: bool) -> str:
    try:
        facts = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(facts, dict):
        return ""

    def number(value: float) -> str:
        formatted = f"{value:,.2f}"
        return formatted.replace(",", " ").replace(".", ",") if cs else formatted

    names = {
        "^GSPC": "S&P 500",
        "^IXIC": "Nasdaq",
        "^DJI": "Dow Jones",
        "^STOXX50E": "Euro Stoxx 50",
    }
    parts = []
    for symbol, fact in facts.items():
        if not isinstance(fact, dict):
            continue
        if symbol == "weather":
            for key, unit in (("celsius", "°C"), ("rain_mm", "mm")):
                if isinstance(fact.get(key), int | float):
                    parts.append(f"{number(fact[key])} {unit}")
        elif isinstance(fact.get("value"), int | float):
            value = fact["value"]
            if 0 < value < 1:
                # Four significant digits: two decimals would show a small rate as zero.
                shown = f"{value:.{3 - math.floor(math.log10(value))}f}"
                shown = shown.replace(".", ",") if cs else shown
            else:
                shown = number(value)
            parts.append(f"{names.get(symbol, symbol)} {shown}")
    return " · ".join(parts)


def _brief_line(row: dict[str, Any], cs: bool) -> str:
    fields = []
    for key in (
        "heading",
        "section_heading",
        "bucket",
        "label",
        "amount",
        "stamp",
        "decision",
        "deadline",
        "outcome",
        "recap",
        "reflection",
        "notice",
        "facts",
        "start",
        "topic",
        "outlet",
        "title",
        "description",
        "consequence",
        "item",
        "who",
    ):
        value = _scalar_text(row.get(key))
        if not value:
            continue
        if key == "facts":
            value = _brief_conditions(value, cs)
        elif key in ("start", "stamp", "deadline") and "T" in value:
            try:
                dt = datetime.fromisoformat(value)
                if dt.tzinfo and row.get("zone"):
                    dt = dt.astimezone(ZoneInfo(str(row["zone"])))
                value = dt.strftime("%-d. %-m. %H:%M" if cs else "%d %b %H:%M")
            except (ValueError, ZoneInfoNotFoundError):
                pass
        elif key == "decision":
            value = f"{row.get('focus') or ('Rozhodnutí' if cs else 'Decision')}: {value}"
        if value:
            fields.append(html.escape(value))
    return "<p>" + " · ".join(fields) + "</p>"


def _render_data_table(
    block: dict[str, Any], *, number: int | None, context: PublicationContext | None
) -> str:
    """A data_table as a table, cards or list rows; an empty one shows its empty state.

    A table with an image column and no explicit `layout` prints as a table and shows
    cards on a phone-width screen, like the web viewer (CSS picks, so a print never does).
    """

    rows = block.get("rows") or block.get("data")
    if _data_table_is_empty(block):
        return _render_empty_state(block.get("empty"), context)
    layout = block.get("layout")
    if layout == "items" and isinstance(rows, list) and isinstance(block.get("item"), dict):
        return _render_item_list(block["item"], rows, context, columns=block.get("columns"))
    if (
        isinstance(rows, list)
        and all(isinstance(row, dict) for row in rows)
        and (
            layout in ("news", "day_agenda", "decision")
            or (
                layout == "list"
                and all("item" in row and ("fold_after" in row or "delta" in row) for row in rows)
            )
        )
    ):
        if layout == "news" and block.get("size_column"):
            return _render_sized_news(block, rows, context)
        cs = _document_locale(context).startswith("cs")
        return "".join(_brief_line(row, cs) for row in rows)
    table = _render_table(block, number=number, context=context)
    # A PDF is never a phone: it keeps the table, so its images are embedded once.
    phone_default = (
        layout is None and has_image_column(block) and (context is None or context.phone_cards)
    )
    if not isinstance(rows, list) or not (layout in {"cards", "list"} or phone_default):
        return table
    number_format = resolve_number_format(
        context.number_format if context else None, block.get("number_format")
    )
    cards = _render_table_layout(
        block,
        rows,
        layout="list" if layout == "list" else "cards",
        number_format=number_format,
        context=context,
    )
    if layout in {"cards", "list"}:
        return cards
    return (
        f'<div class="table-phone-cards">{table}<div class="table-cards-phone">{cards}</div></div>'
    )


_NEWS_SIZE_CLASSES = {"hero": "lead", "large": "secondary", "compact": "row"}


def _render_sized_news(
    block: dict[str, Any], rows: list[dict[str, Any]], context: PublicationContext | None
) -> str:
    """A `news` data_table with `size_column`: one story article per row, sized by its value.

    hero and large keep the image on top; compact is a one-line row with a small
    thumbnail, or the outlet's initial without an image. Unknown values print as large.
    """

    size_key = str(block["size_column"])
    columns = block.get("columns")
    image_column = (
        next(
            (
                column
                for column in columns
                if isinstance(column, dict) and column.get("format") == "image"
            ),
            None,
        )
        if isinstance(columns, list)
        else None
    )
    stories = []
    for row in rows:
        size = _scalar_text(row.get(size_key)).strip().lower()
        style = _NEWS_SIZE_CLASSES.get(size, "secondary")
        compact = style == "row"
        image = (
            _render_table_image(
                row.get(_scalar_text(image_column.get("key"))),
                image_column,
                context,
                class_name="story-image",
            )
            if image_column
            else ""
        )
        title = html.escape(_scalar_text(row.get("title")))
        url = _scalar_text(row.get("url")).strip()
        if title and url.lower().startswith(("http://", "https://")):
            title = f'<a href="{html.escape(url, quote=True)}">{title}</a>'
        outlet = _scalar_text(row.get("outlet")).strip()
        initial = outlet[:1].upper() if compact and not image else ""
        lead = (
            f'<span class="story-initial" aria-hidden="true">{html.escape(initial)}</span>'
            if initial
            else f'<figure class="card-media">{image}</figure>'
            if image
            else ""
        )
        byline = " · ".join(
            html.escape(part)
            for part in (
                outlet,
                _scalar_text(row.get("published_at")),
                _scalar_text(row.get("topic")),
            )
            if part
        )
        consequence = _scalar_text(row.get("consequence"))
        body = f"<p>{html.escape(consequence)}</p>" if consequence and not compact else ""
        stories.append(
            f'<article class="block block-card story {style} sized">{lead}'
            f"<div><small>{byline}</small><h3>{title}</h3>{body}</div></article>"
        )
    return f'<div class="news-stories">{"".join(stories)}</div>'


def _item_due_text(value: Any, zone: str) -> str:
    """A due cell as the document zone's date and time; other text as written."""
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    if len(text) == 10:
        return parsed.strftime("%Y-%m-%d")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    # The document timezone is validated on write.
    return parsed.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")


_ITEM_PRIORITY_LABELS = {
    "en": {"urgent": "Urgent", "high": "High", "normal": "Normal", "low": "Low"},
    "cs": {"urgent": "Urgentní", "high": "Vysoká", "normal": "Běžná", "low": "Nízká"},
}


def _item_priority_svg(priority: str) -> str:
    """The live viewer's priority glyph as inline SVG: three bars filled by level, a
    filled square with an exclamation mark for urgent. The bar characters are in no
    bundled font, so drawn as text they print as empty boxes. Fills are presentation
    attributes for WeasyPrint; screen CSS recolours them per theme."""

    if priority == "urgent":
        shapes = (
            '<rect x="1.5" y="1.5" width="13" height="13" rx="3" fill="#b42318"/>'
            '<rect class="mark" x="7.1" y="4" width="1.8" height="5" rx=".9" fill="#ffffff"/>'
            '<circle class="mark" cx="8" cy="11.4" r="1" fill="#ffffff"/>'
        )
    else:
        filled = {"high": 3, "normal": 2, "low": 1}[priority]
        shapes = "".join(
            f'<rect x="{2 + bar * 4.5:g}" y="{10 - bar * 3.5:g}" width="3" '
            f'height="{4 + bar * 3.5:g}" rx="1" fill="#18212f" '
            f'fill-opacity="{1 if bar < filled else 0.28:g}"/>'
            for bar in range(3)
        )
    return (
        '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" '
        f'focusable="false">{shapes}</svg>'
    )


def _render_item_list(
    item: dict[str, Any],
    rows: list[Any],
    context: PublicationContext | None,
    *,
    columns: Any = None,
) -> str:
    """`layout: "items"` outside the live viewer: what each row says, without its controls.

    A row shows what the live list shows: its priority, kind or state icon, title, note,
    the verbs it offers (as labels: nothing starts from an export), then its badge, kind,
    due time and source (with the source's icon, or its picture when the list's image
    column declares it, embedded through the media resolver). A grouped list
    shows each group as a section that opens on tap with its count in the header;
    collapsed groups start closed, as they do live. Print does not fold sections, so a
    PDF lists every group's rows under its header.
    A board (`group.layout: "columns"`) lists each column as a headed section instead.
    """
    zone = context.timezone if context else "UTC"
    language = "cs" if _document_locale(context).startswith("cs") else "en"
    kinds: dict[str, Any] = item["kinds"] if isinstance(item.get("kinds"), dict) else {}
    source: dict[str, Any] = item["source"] if isinstance(item.get("source"), dict) else {}
    image_columns = [
        column
        for column in (columns if isinstance(columns, list) else [])
        if isinstance(column, dict) and column.get("format") == "image"
    ]
    work: dict[str, Any] = item["work"] if isinstance(item.get("work"), dict) else {}
    verbs = [verb for verb in work.get("verbs") or [] if isinstance(verb, dict)]
    shown_verbs = work.get("inline") if isinstance(work.get("inline"), int) else 0

    def same(a: Any, b: Any) -> bool:
        # Like the viewer's ===: True is not 1, while 1 and 1.0 are one number.
        return isinstance(a, bool) == isinstance(b, bool) and a == b

    def offered(row: dict[str, Any]) -> list[str]:
        """The labels of the verbs the live row shows as buttons (`ui/src/lib/items/view.ts`)."""
        shown = []
        for verb in verbs:
            when = verb.get("when") if isinstance(verb.get("when"), dict) else None
            if when:
                value = row.get(when.get("column"))
                listed = when.get("in")
                if not (
                    any(same(value, entry) for entry in listed)
                    if isinstance(listed, list)
                    else same(value, when.get("equals"))
                ):
                    continue
            shown.append(verb)
        order_column = work.get("verbs_column")
        order = row.get(order_column) if isinstance(order_column, str) else None
        if isinstance(order, str) and order.strip().startswith("["):
            try:
                order = json.loads(order)
            except ValueError:
                order = None
        ranks = [str(entry) for entry in order] if isinstance(order, list) else []
        if ranks:
            shown.sort(
                key=lambda verb: ranks.index(verb["id"]) if verb.get("id") in ranks else len(ranks)
            )
        labels = [str(verb.get("label") or verb.get("id") or "") for verb in shown]
        return [label for label in labels if label][:shown_verbs]

    def picture(value: str) -> str:
        for column in image_columns:
            image = _render_table_image(value, column, context, class_name="rich-item-source-image")
            if image:
                return image
        return ""

    def cell(row: dict[str, Any], key: Any) -> str:
        value = row.get(key) if isinstance(key, str) else None
        return str(value).strip() if isinstance(value, str | int | float) else ""

    def glyph(value: Any) -> str:
        # An image icon (an https URL) has no glyph here: static output never fetches
        # remote images outside the media resolver, so the row keeps its label alone.
        text = value.strip() if isinstance(value, str) else ""
        return "" if "://" in text else icon_symbol(text)

    def entry(row: dict[str, Any]) -> str:
        facts = []
        badge = cell(row, item.get("badge_column"))
        if badge:
            facts.append(f'<strong class="rich-item-badge">{html.escape(badge)}</strong>')
        kind = cell(row, item.get("kind_column"))
        declared = kinds.get(kind) if kind else None
        if kind:
            label = declared.get("label") if isinstance(declared, dict) else None
            facts.append(html.escape(str(label or kind)))
        due_column = item.get("due_column")
        due = _item_due_text(row.get(due_column), zone) if isinstance(due_column, str) else ""
        if due:
            facts.append(f"<time>{html.escape(due)}</time>")
        label = cell(row, source.get("label_column"))
        url = cell(row, source.get("url_column"))
        icon_value = cell(row, source.get("icon_column"))
        shows_source = bool(label) or url.lower().startswith(("https://", "http://"))
        # Only a shown source draws its picture: the first drawing embeds it once.
        mark_html = picture(icon_value) if shows_source and icon_value.startswith("art_") else ""
        mark = "" if mark_html else glyph(icon_value)
        if mark:
            mark_html = (
                f'<span class="rich-item-source-icon" aria-hidden="true">{html.escape(mark)}</span>'
            )
        if url.lower().startswith(("https://", "http://")):
            facts.append(f'<a href="{html.escape(url)}">{mark_html}{html.escape(label or url)}</a>')
        elif label:
            facts.append(f"{mark_html}{html.escape(label)}")
        meta = f'<span class="rich-item-meta">{" · ".join(facts)}</span>' if facts else ""
        head = ""
        priority = cell(row, item.get("priority_column"))
        if priority in ITEM_PRIORITY_BARS:
            name = _ITEM_PRIORITY_LABELS[language][priority]
            head += (
                f'<span class="rich-item-priority priority-{priority}" title="{name}">'
                f"{_item_priority_svg(priority)}"
                f'<span class="sr-only">{name}</span></span>'
            )
        symbol = glyph(cell(row, item.get("icon_column"))) or glyph(
            declared.get("icon") if isinstance(declared, dict) else None
        )
        if symbol:
            head += f'<span class="rich-item-icon" aria-hidden="true">{html.escape(symbol)}</span>'
        title = html.escape(cell(row, item.get("title_column")))
        note = cell(row, item.get("note_column"))
        note_html = f'<span class="rich-item-note">{html.escape(note)}</span>' if note else ""
        labels = offered(row)
        if labels:
            note_html += (
                '<span class="rich-item-verbs">'
                + "".join(
                    f'<span class="rich-item-verb">{html.escape(label)}</span>' for label in labels
                )
                + "</span>"
            )
        muted_column = item.get("muted_column")
        muted = isinstance(muted_column, str) and row.get(muted_column) is True
        return (
            f"<li{' class="rich-item-muted"' if muted else ''}>"
            f'<span class="rich-item-head">{head}<span class="rich-item-title">{title}</span></span>'
            f"{note_html}{meta}</li>"
        )

    listed = [row for row in rows if isinstance(row, dict)]
    group = item.get("group") if isinstance(item.get("group"), dict) else None
    if not group or not isinstance(group.get("column"), str):
        return f'<ul class="rich-item-list">{"".join(entry(row) for row in listed)}</ul>'
    if group.get("layout") == "columns":
        return _render_item_board(group, listed, cell, entry)
    # Groups in the order their first row arrives, as the live list groups them.
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in listed:
        groups.setdefault(cell(row, group["column"]), []).append(row)
    sections = []
    for value, members in groups.items():
        extra = [
            cell(members[0], column)
            for column in group.get("header_columns") or []
            if cell(members[0], column)
        ]
        header = " · ".join(html.escape(text) for text in [value, *extra] if text)
        summary_column = group.get("summary_column")
        if isinstance(summary_column, str) and members[0].get(summary_column) is True:
            sections.append(
                f'<div class="rich-item-group rich-item-group-summary">'
                f'<span class="rich-item-group-name">{header}</span>'
                f'<span class="rich-item-group-count">{len(members)}</span></div>'
            )
            continue
        sections.append(
            f'<details class="rich-item-group"{"" if group.get("collapsed") else " open"}>'
            f'<summary><span class="rich-item-group-name">{header}</span>'
            f'<span class="rich-item-group-count">{len(members)}</span></summary>'
            f'<ul class="rich-item-list">{"".join(entry(row) for row in members)}</ul></details>'
        )
    return f'<div class="rich-item-groups">{"".join(sections)}</div>'


def _render_item_board(
    group: dict[str, Any],
    rows: list[dict[str, Any]],
    cell: Callable[[dict[str, Any], Any], str],
    entry: Callable[[dict[str, Any]], str],
) -> str:
    """A board (`group.layout: "columns"`) outside the live viewer: one headed section per column.

    Columns follow the live board: the group's move targets first, with their labels and
    empty ones kept, then any other group value in row order. A lane column splits the rows
    into outer sections that each hold every column. Everything is a block box (WeasyPrint
    does not lay out a flex row across page breaks), so the columns stack in reading order.
    """
    labels: dict[str, str] = {}
    move = group.get("move")
    for target in (move.get("targets") if isinstance(move, dict) else None) or []:
        if isinstance(target, dict) and isinstance(target.get("value"), str):
            labels.setdefault(target["value"], str(target.get("label") or target["value"]))
    values = list(labels)
    for row in rows:
        value = cell(row, group["column"])
        if value not in labels and value not in values:
            values.append(value)

    def columns(members: list[dict[str, Any]]) -> str:
        sections = []
        for value in values:
            column_rows = [row for row in members if cell(row, group["column"]) == value]
            name = html.escape(labels.get(value, value))
            body = (
                f'<ul class="rich-item-list">{"".join(entry(row) for row in column_rows)}</ul>'
                if column_rows
                else ""
            )
            sections.append(
                f'<section class="rich-item-column"><div class="rich-item-column-head">'
                f'<span class="rich-item-group-name">{name}</span>'
                f'<span class="rich-item-group-count">{len(column_rows)}</span></div>{body}</section>'
            )
        return "".join(sections)

    lane_column = group.get("lane_column")
    if not isinstance(lane_column, str) or not rows:
        return f'<div class="rich-item-board">{columns(rows)}</div>'
    lanes: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        lanes.setdefault(cell(row, lane_column), []).append(row)
    return (
        '<div class="rich-item-board">'
        + "".join(
            f'<details class="rich-item-lane" open><summary>'
            f'<span class="rich-item-group-name">{html.escape(value)}</span>'
            f'<span class="rich-item-group-count">{len(members)}</span></summary>'
            f"{columns(members)}</details>"
            for value, members in lanes.items()
        )
        + "</div>"
    )


def _render_table(
    block: dict[str, Any],
    *,
    number: int | None = None,
    context: PublicationContext | None = None,
) -> str:
    rows = block.get("rows") or block.get("data")
    if not isinstance(rows, list) or not rows:
        return _render_key_values(block)
    headers = block.get("columns")
    header_labels: list[str]
    if isinstance(headers, list):
        header_values = [
            str(item.get("key") or item.get("id") or item.get("label") or "")
            if isinstance(item, dict)
            else str(item)
            for item in headers
        ]
        header_labels = [
            str(item.get("label") or item.get("title") or item.get("key") or item.get("id") or "")
            if isinstance(item, dict)
            else str(item).replace("_", " ").title()
            for item in headers
        ]
    elif isinstance(rows[0], dict):
        header_values = undeclared_keys(rows)
        header_labels = [value.replace("_", " ").title() for value in header_values]
    else:
        header_values = []
        header_labels = []
    head = "".join(f"<th>{html.escape(label)}</th>" for label in header_labels)
    column_defs = [
        column if isinstance(column, dict) else {}
        for column in (headers if isinstance(headers, list) else [])
    ]
    number_format = resolve_number_format(
        context.number_format if context else None, block.get("number_format")
    )
    raw_rows: list[list[Any]] = []
    image_columns = {
        index: column
        for index, column in enumerate(headers if isinstance(headers, list) else [])
        if isinstance(column, dict) and column.get("format") == "image"
    }
    body_rows = []
    for row in rows:
        if isinstance(row, dict):
            cells = [row.get(key, "") for key in header_values]
        elif isinstance(row, list):
            cells = row
        else:
            cells = [row]
        raw_rows.append(list(cells))
        rendered_cells = []
        for index, cell in enumerate(cells):
            formatted = (
                format_column_value(cell, column_defs[index], number_format)
                if index < len(column_defs)
                else None
            )
            if formatted is not None:
                rendered_cells.append(f'<td class="cell-number">{html.escape(formatted)}</td>')
            elif index in image_columns:
                image = _render_table_image(cell, image_columns[index], context)
                rendered_cells.append(
                    f'<td class="cell-image">{image}</td>'
                    if image or cell in (None, "")
                    else '<td class="cell-image"><span class="table-image-missing">'
                    "Image unavailable</span></td>"
                )
            else:
                rendered_cells.append(_render_table_cell(cell, number_format.locale))
        body_rows.append("".join(rendered_cells))
    caption = _text(block, "caption") or _text(block, "description")
    label = f"Table {number}. " if number is not None else ""
    caption_html = (
        f"<caption><strong>{label}</strong>{html.escape(caption)}</caption>"
        if caption or label
        else ""
    )
    short = ' class="short-table"' if len(rows) <= 4 else ""
    footer = table_footer(column_defs, raw_rows, number_format)
    foot = (
        "<tfoot><tr>"
        + "".join(f"<td>{html.escape(text)}</td>" for text in footer)
        + "</tr></tfoot>"
        if footer is not None
        else ""
    )
    return f"<table{short}>{caption_html}<thead><tr>{head}</tr></thead><tbody>{''.join(f'<tr>{row}</tr>' for row in body_rows)}</tbody>{foot}</table>"


def _render_table_cell(cell: object, locale: str) -> str:
    if not isinstance(cell, dict) or "type" not in cell:
        return f"<td>{html.escape(_scalar_text(cell))}</td>"
    cell_type = _class_token(cell.get("type"), fallback="text")
    tone = _class_token(cell.get("tone"), fallback="neutral")
    emphasis = _class_token(cell.get("emphasis"), fallback="normal")
    align = _class_token(cell.get("align"), fallback="start")
    value = cell.get("value")
    label = _text(cell, "label")
    canonical = _scalar_text(value)
    text = label or canonical
    if cell_type == "code":
        content = f"<code>{html.escape(_scalar_text(value))}</code>"
    elif cell_type == "badge":
        content = (
            f'<span class="table-badge tone-{tone}">{_tone_marker(tone, locale)}'
            f"{html.escape(text)}</span>"
        )
    elif cell_type == "progress":
        content = _render_progress(
            {"value": value, "max": cell.get("max"), **({"label": label} if label else {})},
            class_name="table-progress",
        )
    else:
        content = html.escape(text)
    return f'<td class="cell-{cell_type} emphasis-{emphasis}" data-align="{align}">{content}</td>'


def _render_matrix(
    block: dict[str, Any],
    *,
    sources: list[dict[str, Any]],
    number: int | None,
    context: PublicationContext | None,
) -> str:
    rows = _object_list(block.get("rows") or block.get("data"))
    if not rows:
        return _render_key_values(block)
    headers = block.get("columns")
    if isinstance(headers, list):
        header_values = [
            str(item.get("key") or item.get("id") or item.get("label") or "")
            if isinstance(item, dict)
            else str(item)
            for item in headers
        ]
        header_labels = [
            str(item.get("label") or item.get("title") or item.get("key") or item.get("id") or "")
            if isinstance(item, dict)
            else str(item).replace("_", " ").title()
            for item in headers
        ]
    else:
        header_values = [str(key) for key in rows[0]]
        header_labels = [value.replace("_", " ").title() for value in header_values]
    available = _resolve_sources(block.get("sources"), sources) or sources
    row_refs = [_first_present(row, "source_ids", "citations", "sources") for row in rows]
    row_evidence = [_object_list(row.get("evidence") or row.get("rationale")) for row in rows]
    has_evidence = any(
        refs or evidence for refs, evidence in zip(row_refs, row_evidence, strict=True)
    )
    head = "".join(f"<th>{html.escape(label)}</th>" for label in header_labels)
    if has_evidence:
        head += "<th>Evidence</th>"
    body_rows = []
    for row, refs, evidence in zip(rows, row_refs, row_evidence, strict=True):
        recommended = row.get("recommended") in {True, "true", "yes", "recommended", "winner"}
        cells = ""
        positional_values = row.get("values")
        for index, key in enumerate(header_values):
            cell = row.get(key)
            if (
                key not in row
                and isinstance(positional_values, list)
                and index < len(positional_values)
            ):
                cell = positional_values[index]
            value = html.escape(_scalar_text(cell))
            marker = (
                '<strong class="recommendation">Recommended</strong>'
                if recommended and (key in {"option", "name", "title"} or index == 0)
                else ""
            )
            cells += f"<td>{value}{marker}</td>"
        if has_evidence:
            evidence_text = ""
            for item in evidence:
                evidence_title = _text(item, "title") or _text(item, "label")
                evidence_body = (
                    _text(item, "text") or _text(item, "content") or _text(item, "quote")
                )
                if evidence_title:
                    evidence_text += f"<strong>{html.escape(evidence_title)}</strong>"
                if evidence_body:
                    evidence_text += f"<p>{html.escape(evidence_body)}</p>"
            citations = (
                context.cite(refs, available, token=row)
                if context
                else _render_source_links(refs, available)
            )
            cells += f"<td>{evidence_text}{citations or '—'}</td>"
        row_class = ' class="recommended"' if recommended else ""
        body_rows.append(f"<tr{row_class}>{cells}</tr>")
    caption = _text(block, "caption") or _text(block, "description")
    label = f"Table {number}. " if number is not None else ""
    caption_html = (
        f"<caption><strong>{label}</strong>{html.escape(caption)}</caption>"
        if caption or label
        else ""
    )
    short = ' class="short-table"' if len(rows) <= 4 else ""
    return f"<table{short}>{caption_html}<thead><tr>{head}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def _render_items_as_definitions(block: dict[str, Any], locale: str) -> str:
    items = block.get("items") or block.get("data") or block.get("steps")
    if isinstance(items, dict):
        values = [
            f"<div><dt>{html.escape(str(label))}</dt><dd>{_inline_markdown_to_html(value)}</dd></div>"
            for label, value in items.items()
        ]
        return f"<dl>{''.join(values)}</dl>" if values else ""
    if not isinstance(items, list):
        return ""
    values = []
    for item in items:
        if not isinstance(item, dict):
            continue
        label = _text(item, "label") or _text(item, "key") or _text(item, "name")
        value = item.get("value", item.get("text", item.get("content", "")))
        tone = _class_token(item.get("tone"), fallback="neutral")
        values.append(
            f'<div class="tone-{tone}"><dt>{html.escape(label)}</dt>'
            f"<dd>{_tone_marker(tone, locale)}{_inline_markdown_to_html(value)}</dd></div>"
        )
    return f"<dl>{''.join(values)}</dl>" if values else ""


def _render_timeline(block: dict[str, Any], locale: str) -> str:
    items = block.get("items") or block.get("data") or block.get("steps")
    if not isinstance(items, list):
        return ""
    rendered = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        marker = _scalar_text(item.get("time")) or _scalar_text(item.get("step")) or str(index)
        title = _block_title(item) or f"Item {index}"
        if block.get("type") == "steps":
            title = re.sub(rf"^{re.escape(marker)}[.)]\s+", "", title, count=1)
        content = _text(item, "content") or _text(item, "description")
        # An authored status is shown as written; the tone adds its marker.
        status = _scalar_text(item.get("status"))
        tone_html = _tone_marker(_class_token(item.get("tone"), fallback=""), locale)
        rendered.append(
            f"<li><span>{html.escape(marker)}</span><div><strong>{html.escape(title)}</strong>"
            f"{f'<small>{tone_html}{html.escape(status)}</small>' if status or tone_html else ''}"
            f"{_markdown_to_html(content)}</div></li>"
        )
    return f"<ol>{''.join(rendered)}</ol>" if rendered else ""


def _render_day_agenda(block: dict[str, Any], cs: bool = False) -> str:
    raw_items = block.get("items") if "items" in block else block.get("events")
    if not isinstance(raw_items, list):
        raw_items = []
    items = [item for item in raw_items if isinstance(item, dict)]
    tasks = (
        [task for task in block.get("tasks", []) if isinstance(task, dict)]
        if isinstance(block.get("tasks"), list)
        else []
    )
    zone, timezone = _agenda_timezone(block.get("timezone"))
    now_dt = _agenda_datetime(
        block["now"] if "now" in block else block.get("now_iso"),
        zone,
    )
    all_day: list[str] = []
    timed_items: list[tuple[datetime, datetime | None, str, dict[str, Any]]] = []
    for item in items:
        title = _scalar_text(item.get("title") if "title" in item else item.get("label"))
        if not title:
            continue
        if (item.get("all_day") if "all_day" in item else item.get("allDay")) is True:
            all_day.append(f"<span>{html.escape(title)}</span>")
            continue
        start_dt = _agenda_datetime(
            item["start"] if "start" in item else item.get("start_iso", item.get("start_time")),
            zone,
        )
        end_dt = _agenda_datetime(
            item["end"] if "end" in item else item.get("end_iso", item.get("end_time")),
            zone,
        )
        if start_dt is None:
            continue
        if end_dt is not None and end_dt.timestamp() <= start_dt.timestamp():
            end_dt = None
        timed_items.append((start_dt, end_dt, title, item))
    timed_items.sort(
        key=lambda entry: (
            entry[0].timestamp(),
            entry[1].timestamp() if entry[1] else float("inf"),
            entry[2],
        )
    )
    next_index = next(
        (
            index
            for index, (start, end, _title, item) in enumerate(timed_items)
            if item.get("kind") != "free"
            and now_dt is not None
            and (
                start.timestamp() > now_dt.timestamp()
                or (end is not None and start.timestamp() <= now_dt.timestamp() < end.timestamp())
            )
        ),
        None,
    )
    marker_index = (
        sum(
            1
            for start, _end, _title, _item in timed_items
            if start.timestamp() <= now_dt.timestamp()
        )
        if now_dt is not None
        else None
    )
    timed: list[str] = []
    for index, (start_dt, end_dt, title, item) in enumerate(timed_items):
        if marker_index == index and now_dt is not None:
            timed.append(_agenda_marker(now_dt))
        start = start_dt.strftime("%H:%M")
        end = end_dt.strftime("%H:%M") if end_dt else ""
        start_iso = start_dt.isoformat()
        end_iso = end_dt.isoformat() if end_dt else ""
        location = _scalar_text(item.get("location"))
        description = _scalar_text(item.get("description"))
        current = bool(
            now_dt
            and end_dt is not None
            and start_dt.timestamp() <= now_dt.timestamp() < end_dt.timestamp()
        )
        past = bool(
            now_dt
            and (
                (end_dt is not None and end_dt.timestamp() <= now_dt.timestamp())
                or (end_dt is None and start_dt.timestamp() <= now_dt.timestamp())
            )
        )
        classes = " next" if next_index == index else ""
        classes += " free" if item.get("kind") == "free" else ""
        classes += " current" if current else " past" if past else ""
        end_marker = (
            f'<span aria-hidden="true">–</span>'
            f'<time datetime="{html.escape(end_iso, quote=True)}">{html.escape(end)}</time>'
            if end
            else ""
        )
        marker = (
            '<span class="agenda-range">'
            f'<time datetime="{html.escape(start_iso, quote=True)}">{html.escape(start)}</time>'
            f"{end_marker}"
            "</span>"
        )
        timed.append(
            f'<li class="{classes.strip()}"><div class="agenda-time">{marker}</div><div>'
            f"{('<small>Nyní</small>' if cs else '<small>Current</small>') if current and next_index == index else ('<small>Následuje</small>' if cs else '<small>Next</small>') if next_index == index else ''}"
            f"<strong>{html.escape(title)}</strong>"
            f"{f'<span class="agenda-location"> · {html.escape(location)}</span>' if location else ''}"
            f"{f'<p>{html.escape(description)}</p>' if description else ''}</div></li>"
        )
    # `marker_index == len(timed_items)` is also true (0 == 0) when there are
    # no timed items at all -- guard with `timed_items` so the "current
    # time" marker never renders standalone with nothing to anchor against.
    # Without this, an agenda with zero scheduled items showed a second,
    # redundant "now" line directly under the header's own current-time
    # display, and (Python renderer only) that marker-only list made
    # `if timed:` below true, silently hiding the "no events" message.
    if marker_index == len(timed_items) and now_dt is not None and timed_items:
        timed.append(_agenda_marker(now_dt))
    task_items = [
        f"<li>{html.escape(_block_title(task))}</li>"
        for task in tasks[:4]
        if isinstance(task, dict) and _block_title(task)
    ]
    now = now_dt.strftime("%H:%M") if now_dt else ""
    now_iso = now_dt.isoformat() if now_dt else ""
    source = block.get("source")
    source_record = source if isinstance(source, dict) else None
    source_label = _block_title(source_record) if source_record is not None else ""
    source_url = (
        _safe_href(_text(source_record, "url") or _text(source_record, "href"))
        if source_record is not None
        else ""
    )
    refreshed_at = (
        _text(source_record, "refreshed_at") or _text(source_record, "refreshedAt")
        if source_record is not None
        else _text(block, "freshness")
    )
    all_day_html = (
        f'<div class="agenda-all-day"><strong>{"Celý den" if cs else "All day"}</strong>{"".join(all_day)}</div>'
        if all_day
        else ""
    )
    has_schedule = bool(all_day or timed_items or task_items)
    variant = _class_token(block.get("variant"), fallback="timeline")
    timeline_html = (
        f'<ol class="agenda-timeline">{"".join(timed)}</ol>'
        if timed
        else (
            '<p class="agenda-empty">Nothing is scheduled today.</p>'
            if not has_schedule
            else '<p class="agenda-empty">No timed events are scheduled today.</p>'
        )
    )
    header_time = now_dt is not None and not timed_items
    return (
        (
            (
                '<p class="agenda-now">'
                + (
                    f'<time datetime="{html.escape(now_iso, quote=True)}">{html.escape(now)}</time>'
                    if header_time
                    else ""
                )
                + f"<small>{html.escape(timezone)}</small></p>"
                if now_dt is not None
                else ""
            )
            + all_day_html
            + timeline_html
        )
        + (
            f'<div class="agenda-tasks"><strong>{"Úkoly" if cs else "Tasks"} · {len(tasks)}</strong><ul>{"".join(task_items)}</ul></div>'
            if task_items
            else ""
        )
        + (
            "<footer>"
            + (
                f'<a href="{html.escape(source_url, quote=True)}" rel="noreferrer">'
                f"{html.escape(source_label or source_url)}</a>"
                if source_url
                else html.escape(source_label or ("Calendar and tasks" if refreshed_at else ""))
            )
            + (f" · updated {html.escape(refreshed_at)}" if refreshed_at else "")
            + "</footer>"
            if source_label or source_url or refreshed_at
            else ""
        )
        + f'<span class="agenda-variant-label sr-only">Agenda view: {html.escape(variant)}</span>'
    )


_AGENDA_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}"
    r"(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:\d{2})$",
    re.IGNORECASE,
)
_AGENDA_TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")


def _agenda_timezone(value: Any) -> tuple[ZoneInfo, str]:
    name = _scalar_text(value) or "UTC"
    if _AGENDA_TIMEZONE_RE.fullmatch(name) is None:
        return ZoneInfo("UTC"), "UTC"
    try:
        return ZoneInfo(name), name
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC"), "UTC"


def _agenda_datetime(value: Any, zone: ZoneInfo) -> datetime | None:
    text = _scalar_text(value)
    if not text or _AGENDA_TIMESTAMP_RE.fullmatch(text) is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(zone) if parsed.tzinfo is not None else None


def _agenda_marker(now: datetime) -> str:
    return (
        '<li class="agenda-current-marker" aria-label="Current time"><span></span>'
        f'<time datetime="{html.escape(now.isoformat(), quote=True)}">'
        f"{html.escape(now.strftime('%H:%M'))}</time></li>"
    )


# Sparkline paint per metric tone: presentation attributes, since WeasyPrint resolves
# no CSS custom properties inside inline SVG. Screen CSS overrides them per theme.
_METRIC_SPARKLINE_COLORS = {
    "": "#174f7a",
    "positive": "#087f5b",
    "warning": "#b45309",
    "critical": "#b42318",
    "info": "#0e7490",
}


def _render_metric_delta(block: dict[str, Any], delta: str, number_format: Any) -> str:
    """A metric's delta: typed with arrow, sign and direction colour, or plain text.

    Static output has no hover, so a ``delta_detail`` prints after the delta.
    """

    typed = metric_delta(block, number_format)
    detail = _scalar_text(block.get("delta_detail"))
    detail_html = (
        f' <span class="metric-delta-detail">{html.escape(detail)}</span>' if detail else ""
    )
    if typed is not None:
        return (
            f'<p class="metric-delta typed" data-delta-tone="{typed.tone}">'
            f'<span class="metric-delta-change"><span class="metric-delta-arrow" aria-hidden="true">'
            f"{typed.arrow}</span>{html.escape(typed.text)}</span>{detail_html}</p>"
        )
    if not delta:
        return ""
    return f'<p class="metric-delta">{html.escape(delta)}{detail_html}</p>'


def _render_chart(block: dict[str, Any], context: PublicationContext | None = None) -> str:
    width = (
        max(160.0, context.block_width - _surface_inset(block) - _CHART_VISUAL_INSET)
        if context
        else DEFAULT_CHART_WIDTH
    )
    height = None
    if context:
        height = PULSE_CHART_HEIGHT if context.presentation == "pulse" else CHART_HEIGHT
    series_colors = context.series_colors if context else None
    model = normalize_chart(
        block,
        context.number_format if context else None,
        time_zone=context.timezone if context else None,
        plot_width=width,
    )
    description = _text(block, "description")
    source_label = _text(block, "source") or _text(block, "source_label")
    source_url = _safe_href(_text(block, "source_url"))
    timestamp = _text(block, "observed_at") or _text(block, "timestamp")
    description_html = (
        f'<p class="chart-description">{html.escape(description)}</p>' if description else ""
    )
    source_text = html.escape(source_label or source_url)
    source_html = (
        f'<a href="{html.escape(source_url, quote=True)}">{source_text}</a>'
        if source_url
        else source_text
    )
    cs = _document_locale(context).startswith("cs")
    source_label, update_label = ("Zdroj", "Aktualizováno") if cs else ("Source", "Updated")
    source_line = (
        '<p class="data-source">'
        f"{f'{source_label}: {source_html}' if source_html else ''}"
        f"{f' · {update_label}: {html.escape(timestamp)}' if timestamp else ''}</p>"
        if source_html or timestamp
        else ""
    )
    if model is not None:
        headers, rows = chart_rows(model, _block_title(block) or None)
        # Explicit labels: bare string columns would be title-cased like identifiers.
        columns = [{"key": f"c{index}", "label": label} for index, label in enumerate(headers)]
        table = _render_table(
            {"columns": columns, "rows": rows, "caption": "Data grafu" if cs else "Chart data"}
        )
        if (
            context
            and context.render_target == "pdf"
            and _text(block, "description")
            and model.description
        ):
            table = ""
        accessible = html.escape(model.description)
        description_id = (
            "chart-description-"
            + hashlib.sha256(
                json.dumps(block, ensure_ascii=False, sort_keys=True, default=str).encode()
            ).hexdigest()[:12]
        )
        return (
            description_html
            + f'<div class="chart-visual" aria-describedby="{description_id}">'
            + render_chart_svg(
                model,
                width=width,
                height=height,
                font_family=_PRINT_FONT_FAMILY,
                series_colors=series_colors,
            )
            + "</div>"
            + f'<p class="sr-only" id="{description_id}">{accessible}</p>'
            # Provenance closes the data table; print CSS expands it after the table.
            + '<details class="chart-data"><summary>View data table</summary>'
            + table
            + source_line
            + "</details>"
        )
    return (
        description_html
        + "<p>Chart data is unavailable; see the source for current values.</p>"
        + source_line
    )


_STANDALONE_THEME_BOOTSTRAP = r"""
(() => {
  // Deliverables default to dark regardless of OS preference until Cognis
  // ships app-wide theming: there is no per-deliverable theme toggle, so
  // resolving `system`/a stored choice via prefers-color-scheme used to
  // leave this page stuck light on a light-OS machine (or stuck on a
  // stale stored choice) with no way back to dark.
  // `data-resolved-theme="light"` is still supported by the CSS for when
  // app-wide theming lands; this bootstrap just never sets it.
  const root = document.documentElement;
  root.dataset.resolvedTheme = 'dark';
  root.style.colorScheme = 'dark';
})();
"""

# Runs in <head>, before the header is parsed: image error events do not bubble,
# so a capturing listener hides a failed icon and its type glyph takes its place.
_IDENTITY_IMAGE_FALLBACK = r"""
document.addEventListener('error', (event) => {
  const target = event.target;
  if (target instanceof HTMLImageElement && target.classList.contains('viewer-identity-image')) {
    target.hidden = true;
  }
}, true);
"""

_STANDALONE_INTERACTIONS = r"""
(() => {
  let downloadStarted = false;
  document.querySelector('[data-download-pdf]')?.addEventListener('click', async (event) => {
    event.preventDefault();
    const link = event.currentTarget;
    if (downloadStarted) return;
    downloadStarted = true;
    link.classList.remove('error');
    link.classList.add('pending');
    link.setAttribute('aria-disabled', 'true');
    link.setAttribute('aria-label', 'Preparing PDF download');
    link.setAttribute('title', 'Preparing PDF download');
    try {
      const response = await fetch(link.href, { credentials: 'same-origin' });
      if (!response.ok) throw new Error(`PDF export failed (${response.status})`);
      const sanitizeFilename = (value) => {
        const leaf = String(value || '').replace(/\\/g, '/').split('/').pop() || '';
        const safe = leaf.replace(/[\u0000-\u001f\u007f"<>:|?*]/g, '-').replace(/^\.+/, '').trim();
        return safe && safe !== '.' && safe !== '..' ? safe.slice(0, 180) : '';
      };
      const dispositionFilename = (header) => {
        if (!header || /[\r\n]/.test(header)) return '';
        const extended = header.match(/(?:^|;)\s*filename\*\s*=\s*UTF-8''([^;]*)/i);
        if (extended) {
          try { return sanitizeFilename(decodeURIComponent(extended[1].trim().replace(/^"|"$/g, ''))); }
          catch {}
        }
        const plain = header.match(/(?:^|;)\s*filename\s*=\s*(?:"((?:\\.|[^"])*)"|([^;]*))/i);
        return sanitizeFilename((plain?.[1] || plain?.[2] || '').replace(/\\(.)/g, '$1'));
      };
      const filename = dispositionFilename(response.headers.get('Content-Disposition'))
        || `${sanitizeFilename(document.title) || 'deliverable'}.pdf`;
      const blobUrl = URL.createObjectURL(await response.blob());
      const download = document.createElement('a');
      download.href = blobUrl;
      download.download = filename.toLowerCase().endsWith('.pdf') ? filename : `${filename}.pdf`;
      document.body.append(download);
      download.click();
      download.remove();
      window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
    } catch {
      link.classList.add('error');
      link.setAttribute('aria-label', 'PDF download failed; retry');
      link.setAttribute('title', 'PDF download failed; retry');
    } finally {
      downloadStarted = false;
      link.classList.remove('pending');
      link.removeAttribute('aria-disabled');
      if (!link.classList.contains('error')) {
        link.setAttribute('aria-label', 'Download PDF');
        link.setAttribute('title', 'Download PDF');
      }
    }
  });

  const toc = document.querySelector('.document-toc');
  const tocToggle = document.querySelector('[data-toc-toggle]');
  const tocClose = document.querySelector('[data-toc-close]');
  const tocBackdrop = document.querySelector('[data-toc-backdrop]');
  const tocMedia = matchMedia('(max-width: 720px)');
  let tocRestoreFocus = null;
  const setTocOpen = (open, restoreFocus = true) => {
    if (!toc || !tocMedia.matches) return;
    toc.classList.toggle('open', open);
    tocBackdrop?.classList.toggle('open', open);
    document.body.classList.toggle('toc-open', open);
    tocToggle?.setAttribute('aria-expanded', String(open));
    if (open) {
      tocRestoreFocus = document.activeElement;
      toc.setAttribute('role', 'dialog');
      toc.setAttribute('aria-modal', 'true');
      requestAnimationFrame(() => {
        if (toc.classList.contains('open')) tocClose?.focus({ preventScroll: true });
      });
      window.setTimeout(() => {
        if (toc.classList.contains('open')) tocClose?.focus({ preventScroll: true });
      }, 200);
    } else {
      toc.removeAttribute('role');
      toc.removeAttribute('aria-modal');
      if (restoreFocus && tocRestoreFocus?.isConnected) {
        tocRestoreFocus.focus({ preventScroll: true });
      }
      tocRestoreFocus = null;
    }
  };
  tocToggle?.addEventListener('click', () => setTocOpen(true));
  tocClose?.addEventListener('click', () => setTocOpen(false));
  tocBackdrop?.addEventListener('click', () => setTocOpen(false));
  toc?.addEventListener('click', (event) => {
    const link = event.target.closest?.('a[href^="#"]');
    if (!link) return;
    const target = document.querySelector(link.getAttribute('href'));
    if (!target) return;
    event.preventDefault();
    if (tocMedia.matches) setTocOpen(false, false);
    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    target.focus({ preventScroll: true });
    history.replaceState(history.state, '', link.getAttribute('href'));
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && toc?.classList.contains('open')) {
      event.preventDefault();
      setTocOpen(false);
      return;
    }
    if (event.key !== 'Tab' || !toc?.classList.contains('open')) return;
    const focusable = [...toc.querySelectorAll('a[href], button:not([disabled])')]
      .filter((node) => node.getClientRects().length > 0);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  document.addEventListener('focusin', (event) => {
    if (toc?.classList.contains('open') && !toc.contains(event.target)) {
      tocClose?.focus({ preventScroll: true });
    }
  });
  tocMedia.addEventListener?.('change', (event) => {
    if (!event.matches && toc?.classList.contains('open')) setTocOpen(false, false);
  });
  if (toc && 'IntersectionObserver' in window) {
    const links = [...toc.querySelectorAll('a[href^="#"]')];
    const observer = new IntersectionObserver((entries) => {
      const current = entries.filter((entry) => entry.isIntersecting)
        .sort((left, right) => left.boundingClientRect.top - right.boundingClientRect.top)[0];
      if (!current?.target.id) return;
      for (const link of links) {
        const active = link.getAttribute('href') === `#${current.target.id}`;
        link.classList.toggle('active', active);
        if (active) link.setAttribute('aria-current', 'location');
        else link.removeAttribute('aria-current');
      }
    }, { rootMargin: '-12% 0px -72% 0px' });
    for (const link of links) {
      const target = document.querySelector(link.getAttribute('href'));
      if (target) observer.observe(target);
    }
  }
})();
"""


# WeasyPrint clips an absolutely placed image inside an inline-grid tile to a thin strip, so the PDF lays the
# document icon out in normal flow; browser HTML keeps the rules in `_CSS`.
_PDF_ICON_CSS = """
.viewer-identity-slot { position: relative; display: inline-block; flex: none; width: 1.5rem; height: 1.5rem; overflow: hidden; box-sizing: border-box; border: 1px solid var(--badge-line); border-radius: .375rem; color: var(--accent); }
.viewer-identity-type { display: block; width: 1rem; height: 1rem; margin: .1875rem auto; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linejoin: round; }
.viewer-identity-image { position: static; inset: auto; display: block; width: 100%; max-width: 100%; height: 100%; object-fit: cover; }
"""


_CSS = """
.external-link-mark { display: inline-block; width: .75em; height: .75em; margin-inline-start: .2em; opacity: .6; vertical-align: baseline; }
.external-link-mark svg { display: block; width: 100%; height: 100%; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
@font-face { font-family: "Archivo Print"; src: url('cognis-asset:archivo'); font-weight: 400; }
@font-face { font-family: "JetBrains Print"; src: url('cognis-asset:jetbrains-mono'); font-weight: 400; }
@font-face { font-family: "Noto Emoji Vendored"; src: __EMOJI_FONT_SOURCE__; font-style: normal; font-weight: 400; font-display: block; }
:root {
  color-scheme: light;
  --page-bg: #f5f7fa; --surface: #fff; --text: #18212f; --muted: #526170;
  --subtle: #5b6976; --line: #cfd6dc; --strong-line: #596b7a; --accent: #174f7a;
  --soft: #eef1f3; --code-bg: #17202c; --code-text: #edf2f7;
  --label: #405162; --eyebrow: #47647d; --heading-detail: #283b4c;
  --decorative: #557894; --quote: #344657; --badge-line: #aeb9c4;
  --row-line: #d7dde2; --pulse-bg: #ecebe6; --active-bg: #eef5f8;
  --shadow: rgb(24 33 47 / .07); --focus: #0e7490; --danger: #b42318;
  --surface-raised: #f8fafc; --surface-accent: #e8f4f8; --positive: #087f5b;
  --warning: #b45309; --chart-1: #0e7490; --chart-2: #7c3aed; --chart-3: #db2777; --chart-4: #15803d;
  --rich-surface: var(--surface); --rich-surface-raised: var(--surface-raised);
  --rich-text: var(--text); --rich-muted: var(--subtle); --rich-line: var(--line); --rich-accent: var(--accent);
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;

  /* Canonical scale, shared by name and value with the Svelte web renderer's
     --rich-fs-*/--rich-fw-*/--rich-lh-*/--rich-ls-*/--rich-space-*/
     --rich-radius-* tokens (ui/src/lib/components/rich/rich-blocks.css).
     This is the renderer-convergence half of the design-system polish pass:
     both renderers consume the same named steps instead of two independently
     drifting sets of hardcoded values. Only screen-context rules below use
     these; @media print and the physical mm/pt-based Pulse print rules keep
     their own page-physical units, which are a different concern. */
  --rich-fs-3xs: 0.68rem;
  --rich-fs-2xs: 0.72rem;
  --rich-fs-xs: 0.78rem;
  --rich-fs-sm: 0.85rem;
  --rich-fs-sm-plus: 0.92rem;
  --rich-fs-base: 1rem;
  --rich-fs-md: 1.08rem;
  --rich-fs-lg: 1.18rem;
  --rich-fs-xl: 1.3rem;
  --rich-fs-2xl: 1.45rem;
  --rich-fs-label: 0.875rem;
  --rich-fs-section: 1.3125rem;
  --rich-fs-metric-value: clamp(1.75rem, 8vw, 2rem);
  --rich-fs-display: clamp(1.85rem, 4vw, 2.8rem);
  --rich-fw-label: 550;
  --rich-fw-medium: 500;
  --rich-fw-semibold: 700;
  --rich-fw-bold: 800;
  --rich-lh-tight: 1.06;
  --rich-lh-snug: 1.15;
  --rich-lh-normal: 1.4;
  --rich-lh-relaxed: 1.55;
  --rich-lh-loose: 1.7;
  --rich-ls-tighter: -0.04em;
  --rich-ls-tight: -0.035em;
  --rich-ls-snug: -0.025em;
  --rich-ls-normal: 0;
  --rich-ls-wide: 0.08em;
  --rich-ls-wider: 0.14em;
  --rich-space-1: 0.25rem;
  --rich-space-2: 0.5rem;
  --rich-space-3: 0.75rem;
  --rich-space-4: 1rem;
  --rich-space-5: 1.25rem;
  --rich-space-6: 1.5rem;
  --rich-radius-lg: 1.35rem;
  --rich-radius-md: 1.1rem;
  --rich-radius-sm-plus: 0.85rem;
  --rich-radius-sm: 0.65rem;
  --rich-radius-xs: 0.45rem;
  --rich-radius-pill: 999px;

  /* Density mode, mirroring the web renderer's data-rich-density attribute
     (set from the same block-mix heuristic, see _document_density()).
     "airy" is the default (research/publication/notes reading comfort);
     dashboards/RCA/ops archetypes get tighter block spacing and page
     padding via [data-rich-density="dense"] below. */
  --rich-density-block-gap: 1.65rem;
  --rich-density-page-pad: clamp(1.25rem, 3vw, 2.25rem);
}
body[data-rich-density="dense"], body[data-rich-density="compact"] {
  --rich-density-block-gap: 1.75rem;
  --rich-density-page-pad: clamp(1rem, 2.4vw, 1.7rem);
}
/* Paper is light: a dark reader prints with the light palette above. */
@media not print { :root[data-resolved-theme="dark"] {
  color-scheme: dark;
  --page-bg: #020617; --surface: #081525; --text: #e5f4ff; --muted: #a8bdd0;
  --subtle: #89a4bb; --line: #263d52; --strong-line: #4f6f87; --accent: #67e8f9;
  --soft: #102438; --code-bg: #010a14; --code-text: #dff8ff;
  --label: #c4d9e8; --eyebrow: #8eeeff; --heading-detail: #e5f4ff;
  --decorative: #6bbbd3; --quote: #d2e7f5; --badge-line: #55738a;
  --row-line: #29445a; --pulse-bg: #020617; --active-bg: #123047;
  --shadow: rgb(0 0 0 / .32); --focus: #a5f3fc; --danger: #fda4af;
  --surface-raised: #0d2032; --surface-accent: #103349; --positive: #5eead4;
  --warning: #fdba74; --chart-1: #67e8f9; --chart-2: #c4b5fd; --chart-3: #f9a8d4; --chart-4: #86efac;
  --rich-surface: var(--surface); --rich-surface-raised: var(--surface-raised);
  --rich-text: var(--text); --rich-muted: var(--subtle); --rich-line: var(--line); --rich-accent: var(--accent);
} }
* { box-sizing: border-box; }
html, body { max-width: 100%; }
body { margin: 0; background: var(--page-bg); color: var(--text); overflow-wrap: anywhere; transition: background-color .18s ease, color .18s ease; }
.page { width: min(calc(100% - 2rem), 72rem); margin: 0 auto; padding: 1.25rem 0 4rem; }
body[data-rich-canvas="wide"] .page { width: min(calc(100% - 2rem), 92rem); }
.document-header { display: flex; gap: 1.5rem; align-items: flex-start; justify-content: space-between; margin: 0 0 1.5rem; padding: 0 0 1.1rem; border-bottom: 1px solid var(--strong-line); }
.document-header > div { min-width: 0; }
.document-header nav { display: flex; flex: none; gap: .5rem; }
.eyebrow { margin: 0 0 .6rem; color: var(--eyebrow); font-size: var(--rich-fs-2xs); font-weight: var(--rich-fw-bold); letter-spacing: var(--rich-ls-wider); text-transform: uppercase; }
.viewer-identity { display: inline-flex; align-items: center; gap: .35rem; margin: 0 0 .65rem; color: var(--label); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-semibold); }
.viewer-identity-icon { display: inline-grid; width: 1.3rem; height: 1.3rem; place-items: center; border: 1px solid var(--badge-line); border-radius: var(--rich-radius-pill); color: var(--accent); }
.viewer-identity-slot { position: relative; display: inline-grid; flex: none; width: 1.5rem; height: 1.5rem; place-items: center; overflow: hidden; box-sizing: border-box; border: 1px solid var(--badge-line); border-radius: .375rem; color: var(--accent); }
.viewer-identity-type { width: 1rem; height: 1rem; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linejoin: round; }
.viewer-identity-image { position: absolute; inset: -1px; display: block; width: 1.5rem; max-width: 1.5rem; height: 1.5rem; object-fit: cover; }
.viewer-identity-image[hidden], .viewer-identity-image:not([hidden]) + .viewer-identity-type { display: none; }
h1 { max-width: 48rem; margin: 0; font-family: inherit; font-size: var(--rich-fs-display); line-height: var(--rich-lh-tight); letter-spacing: var(--rich-ls-tight); }
.subtitle { max-width: 48rem; margin: .8rem 0 0; color: var(--muted); font-size: var(--rich-fs-md); line-height: var(--rich-lh-relaxed); }
.badges { display: flex; flex-wrap: wrap; gap: .4rem; margin: .9rem 0 0; }
.badges span { border: 1px solid var(--badge-line); border-radius: var(--rich-radius-pill); padding: .22rem .5rem; color: var(--label); font-size: var(--rich-fs-2xs); font-weight: var(--rich-fw-semibold); }
.badges .tone-info { border-color: var(--accent); color: var(--accent); }
.badges .tone-success { border-color: var(--positive); color: var(--positive); }
.badges .tone-warning { border-color: var(--warning); color: var(--warning); }
.badges .tone-danger { border-color: var(--danger); color: var(--danger); }
.action { display: inline-grid; width: 2.75rem; height: 2.75rem; place-items: center; border: 1px solid var(--line); border-radius: var(--rich-radius-pill); color: var(--accent); background: var(--surface); text-decoration: none; cursor: pointer; transition: transform .14s ease, border-color .14s ease, background .14s ease; }
.action:hover { border-color: var(--accent); background: var(--soft); transform: translateY(-1px); }
.action:active { transform: translateY(1px); }
.action:focus-visible, a:focus-visible { outline: 3px solid var(--focus); outline-offset: 3px; }
.action.error { border-color: var(--danger); color: var(--danger); }
.action.pending { cursor: progress; opacity: .65; animation: action-pulse 1s ease-in-out infinite alternate; pointer-events: none; }
@keyframes action-pulse { to { opacity: 1; } }
.action svg { width: 1.2rem; height: 1.2rem; fill: none; stroke: currentColor; stroke-linecap: round; stroke-linejoin: round; stroke-width: 1.8; }
.document { background: var(--surface); padding: var(--rich-density-page-pad); box-shadow: 0 12px 36px var(--shadow); }
.document-layout { display: grid; grid-template-columns: minmax(10rem, 12rem) minmax(0, 1fr); gap: clamp(1rem, 2.5vw, 2rem); }
.document-layout:not(:has(.document-toc)) { display: block; }
.document-content { min-width: 0; }
.toc-action, .toc-backdrop, .toc-drawer-header { display: none; }
.document-toc { position: sticky; top: 1rem; align-self: start; min-width: 0; max-height: calc(100vh - 2rem); overflow: auto; margin: 0; border-left: 1px solid var(--line); padding: 0 0 0 .7rem; }
.toc-title { margin: 0 0 .5rem; color: var(--muted); font-family: inherit; font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); }
.document-toc ol { margin: 0; padding: 0; list-style: none; }
.document-toc li { margin: .08rem 0; }
.document-toc li > ol { margin-left: .45rem; border-left: 1px solid var(--line); padding-left: .55rem; }
.document-toc li[data-level="3"] { font-size: .92em; }
.document-toc li[data-level="4"] { font-size: .86em; }
.document-toc a { display: block; border-radius: .35rem; color: inherit; padding: .3rem .4rem; text-decoration: none; }
.document-toc a:hover, .document-toc a.active { background: var(--soft); color: var(--accent); }
.document-toc a::after { content: leader(".") target-counter(attr(href), page); color: var(--subtle); }
.block { margin: 0 0 var(--rich-density-block-gap); }
.block[data-surface="subtle"], .block-presentation[data-surface="subtle"] { background: var(--soft); padding: var(--rich-space-3); }
.block[data-surface="outlined"], .block-presentation[data-surface="outlined"] { border: 1px solid var(--line); border-radius: var(--rich-radius-sm); padding: var(--rich-space-3); }
.block[data-surface="raised"], .block-presentation[data-surface="raised"] { background: var(--surface-raised); border-radius: var(--rich-radius-sm); padding: var(--rich-space-3); box-shadow: 0 8px 24px var(--shadow); }
.block[data-surface="accent"], .block-presentation[data-surface="accent"] { border-left: .25rem solid var(--accent); background: var(--surface-accent); padding: var(--rich-space-3); }
[data-span="2"] { grid-column: span 2; }
[data-span="3"] { grid-column: span 3; }
[data-span="4"] { grid-column: span 4; }
.block-section-header { border-bottom: 1px solid var(--line); padding-bottom: var(--rich-space-3); }
.section-link { float: right; margin-left: 1rem; font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); text-decoration: none; }
.section-link-row { overflow: hidden; margin: .35rem 0 0; }
.block > h2, .block > .grid-preamble > h2 { margin: 0 0 .7rem; font-family: inherit; font-size: var(--rich-fs-section); font-weight: 600; line-height: var(--rich-lh-snug); }
.block-callout, .block-status { border-left: .25rem solid var(--decorative); background: var(--soft); padding: var(--rich-space-3) var(--rich-space-4); }
.block-callout.tone-positive, .block-callout.tone-success { --decorative: var(--positive); background: color-mix(in srgb, var(--positive) 12%, var(--surface)); }
.block-callout.tone-warning { --decorative: var(--warning); background: color-mix(in srgb, var(--warning) 16%, var(--surface)); }
.block-callout.tone-critical, .block-callout.tone-danger { --decorative: var(--danger); background: color-mix(in srgb, var(--danger) 10%, var(--surface)); }
.block-callout.tone-info { --decorative: var(--accent); }
.block-card { position: relative; padding: .35rem 0 .8rem; }
.block-card.card-variant-editorial, .block-card.card-variant-feature { background: linear-gradient(145deg, var(--surface-accent), var(--surface-raised) 72%); }
.block-card.card-variant-editorial { border-bottom: 1px solid var(--row-line); background: transparent; }
.block-card.card-variant-feature { min-height: 11rem; border-radius: var(--rich-radius-sm-plus); padding: clamp(1.1rem, 3vw, 1.6rem); box-shadow: 0 8px 24px var(--shadow); }
.block-card.card-variant-visual { overflow: hidden; border: 1px solid var(--line); border-radius: var(--rich-radius-sm-plus); background: var(--surface-raised); padding: 0 clamp(1rem, 3vw, 1.4rem) 1rem; box-shadow: 0 8px 24px var(--shadow); }
.block-card.card-variant-visual .card-media { margin: 0 calc(-1 * clamp(1rem, 3vw, 1.4rem)) .9rem; border-radius: 0; }
.block-card.card-variant-visual .card-media img { aspect-ratio: 4 / 3; max-height: none; }
.product-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr)); gap: var(--rich-space-3); margin: .6rem 0 1rem; }
.product-card { display: flex; flex-direction: column; overflow: hidden; border: 1px solid var(--line); border-radius: var(--rich-radius-sm-plus); background: var(--surface-raised); padding: 0 1rem 1rem; break-inside: avoid; }
.product-card.recommended { border: 2px solid var(--accent); }
.product-card .card-media { margin: 0 -1rem .8rem; border-radius: 0; }
.product-card .card-media img { aspect-ratio: 4 / 3; max-height: none; }
.product-card h4 { margin: .2rem 0 .3rem; }
.product-badge { align-self: flex-start; margin: 0 0 .3rem; border-radius: var(--rich-radius-pill); background: var(--accent); color: var(--surface); padding: .1rem .6rem; font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-bold); }
.product-facts { margin: 0 0 .4rem; color: var(--muted); font-size: var(--rich-fs-sm); }
.product-price { color: var(--text); font-size: var(--rich-fs-md); }
.product-summary { margin: 0 0 .5rem; }
.product-criteria { display: flex; flex-wrap: wrap; gap: .3rem; margin: 0 0 .5rem; padding: 0; list-style: none; font-size: var(--rich-fs-xs); }
.product-criteria li { border-radius: var(--rich-radius-xs); background: var(--soft); padding: .15rem .45rem; }
.product-pros, .product-cons { margin: 0 0 .4rem; padding-left: 1.1rem; font-size: var(--rich-fs-sm); }
.product-pros li::marker { content: "✓  "; color: var(--positive); }
.product-cons li::marker { content: "✗  "; color: var(--danger); }
.product-link { margin-top: auto; align-self: flex-start; font-weight: var(--rich-fw-bold); }
.product-table th.recommended, .product-table td.recommended { background: var(--surface-accent); }
.block-card.card-variant-action { border-left: .28rem solid var(--accent); background: var(--surface-raised); padding: var(--rich-space-3) var(--rich-space-4); }
.block-card.card-variant-status { border-radius: var(--rich-radius-sm); background: var(--surface-raised); padding: var(--rich-space-3) var(--rich-space-4); box-shadow: inset 0 .22rem 0 var(--decorative); }
.block-card.card-variant-metric { border-radius: var(--rich-radius-sm); background: linear-gradient(160deg, var(--surface-raised), var(--surface-accent)); padding: var(--rich-space-3) var(--rich-space-4); }
.block-card.card-variant-compact { border-radius: var(--rich-radius-xs); padding: var(--rich-space-3) .85rem; box-shadow: none; }
.block-card.tone-positive { --decorative: var(--positive); }
.block-card.tone-warning { --decorative: var(--warning); }
.block-card.tone-critical, .block-card.tone-danger { --decorative: var(--danger); }
.card-media { margin: 0 0 .85rem; overflow: hidden; border-radius: var(--rich-radius-xs); }
.card-variant-feature .card-media { margin: -1.6rem -1.6rem .95rem; border-radius: var(--rich-radius-sm-plus) var(--rich-radius-sm-plus) 0 0; }
.card-media img { display: block; width: 100%; aspect-ratio: 16 / 9; max-height: 18rem; object-fit: cover; }
.card-media figcaption { margin: 0; padding: .35rem .55rem; background: var(--soft); color: var(--subtle); font-size: var(--rich-fs-2xs); }
.card-media.media-placement-leading { float: left; width: min(9rem, 38%); margin: 0 .9rem .5rem 0; border-radius: var(--rich-radius-sm); }
.card-media.media-placement-background { opacity: .82; }
.card-media.media-placement-aside { float: right; width: min(22rem, 38%); margin: 0 0 1rem 1.5rem; border-radius: var(--rich-radius-md); }
.card-media.media-placement-aside img { aspect-ratio: auto; max-height: 12rem; object-fit: contain; }
.card-icon { display: inline-grid; min-width: 2rem; min-height: 2rem; place-items: center; margin: 0 0 .55rem; border-radius: var(--rich-radius-xs); background: var(--soft); font-size: 1.2rem; }
.card-dek { margin: -.25rem 0 .7rem; color: var(--muted); font-size: var(--rich-fs-sm-plus); line-height: var(--rich-lh-snug); }
.card-headline-link { color: inherit; text-decoration: none; }
.card-headline-link:hover { color: var(--accent); text-decoration: underline; }
.block-card.card-variant-action .card-headline-link { display: inline-block; border: 1px solid var(--accent); border-radius: var(--rich-radius-sm); padding: .35rem .85rem; color: var(--accent); font-size: var(--rich-fs-md); text-decoration: none; }
.block-card.card-variant-action .card-headline-link::after { content: " →"; }
.block-card.card-variant-action .card-headline-link:hover { background: var(--surface-accent); text-decoration: none; }
.block-quote { margin-right: 0; margin-left: 0; border-left: .2rem solid var(--strong-line); background: var(--soft); padding: .75rem 1.1rem; color: var(--text); }
.block-quote p { margin: 0; font-family: inherit; font-size: var(--rich-fs-md); }
.block-quote footer { margin-top: .45rem; color: var(--muted); font-size: var(--rich-fs-sm); }
.block-metric { display: inline-block; min-width: 10rem; margin-right: 1rem; border-radius: var(--rich-radius-md); background: var(--surface-raised); box-shadow: 0 1px 2px var(--shadow), 0 6px 18px -8px var(--shadow); padding: .9rem 1.1rem; vertical-align: top; }
.block-grid > .block-metric, .block-columns > .block-metric { margin-right: 0; }
.metric-label { display: flex; align-items: center; gap: .5rem; margin: 0; color: var(--muted); font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); }
.metric-label:not(.has-icon)::before { content: ""; flex: none; width: .5rem; height: .5rem; border-radius: 50%; background: var(--subtle); }
.metric-label .layout-tile { width: 1.7rem; height: 1.7rem; font-size: 1.1rem; line-height: 1; }
.block-metric.tone-positive .metric-label::before { background: var(--positive); }
.block-metric.tone-warning .metric-label::before { background: var(--warning); }
.block-metric.tone-critical .metric-label::before { background: var(--danger); }
.block-metric.tone-info .metric-label::before { background: var(--accent); }
.metric-delta { margin: 0; color: var(--subtle); font-size: var(--rich-fs-xs); }
.metric-delta.typed .metric-delta-change { font-weight: var(--rich-fw-semibold); font-variant-numeric: tabular-nums; }
.metric-delta-arrow { margin-right: .25em; font-size: .85em; }
.metric-delta[data-delta-tone="positive"] .metric-delta-change { color: var(--positive); }
.metric-delta[data-delta-tone="critical"] .metric-delta-change { color: var(--danger); }
.metric-delta-detail { color: var(--subtle); }
.metric-sparkline { display: block; width: 100%; height: 36px; margin-top: .45rem; }
@media screen {
  .metric-sparkline polyline { stroke: var(--accent); }
  .metric-sparkline polygon, .metric-sparkline circle { fill: var(--accent); }
  .block-metric.tone-positive .metric-sparkline polyline { stroke: var(--positive); }
  .block-metric.tone-positive .metric-sparkline :is(polygon, circle) { fill: var(--positive); }
  .block-metric.tone-warning .metric-sparkline polyline { stroke: var(--warning); }
  .block-metric.tone-warning .metric-sparkline :is(polygon, circle) { fill: var(--warning); }
  .block-metric.tone-critical .metric-sparkline polyline { stroke: var(--danger); }
  .block-metric.tone-critical .metric-sparkline :is(polygon, circle) { fill: var(--danger); }
}
.metric-value { margin: .3rem 0 .15rem; font-size: var(--rich-fs-metric-value); font-weight: var(--rich-fw-bold); letter-spacing: var(--rich-ls-snug); line-height: 1.1; overflow-wrap: normal; word-break: normal; }
.block-metric.tone-positive .metric-value { color: var(--positive); }
.block-metric.tone-critical .metric-value { color: var(--danger); }
.tone-marker { display: inline-block; margin-right: .35em; vertical-align: -.12em; line-height: 0; }
.metric-label .tone-marker { margin: 0 0 0 .5em; }
.tone-marker[data-tone="positive"], .tone-positive > dd { color: var(--positive); }
.tone-marker[data-tone="warning"], .tone-warning > dd { color: var(--warning); }
.tone-marker[data-tone="critical"], .tone-critical > dd { color: var(--danger); }
.tone-marker[data-tone="info"], .tone-info > dd { color: var(--accent); }
/* Follow the theme on screen; print keeps the light-theme stroke attributes. */
@media screen { .tone-marker svg { stroke: currentColor; } }
td.cell-number, tfoot td { font-variant-numeric: tabular-nums; }
td.cell-number { text-align: right; white-space: nowrap; }
tfoot td { border-top: 2px solid var(--strong-line); font-weight: var(--rich-fw-bold); }
.metric-unit, .dashboard-value span { margin-left: .25rem; font-size: .53em; font-weight: var(--rich-fw-semibold); letter-spacing: 0; }
.metric-value .metric-unit { color: var(--muted); }
.metric-unit.joined { margin-left: 0; }
.metric-description { max-width: 22rem; margin: .25rem 0 0; color: var(--muted); font-size: var(--rich-fs-label); line-height: var(--rich-lh-normal); }
.metric-progress, .table-progress { display: grid; gap: .25rem; color: var(--subtle); font-size: var(--rich-fs-xs); }
.metric-progress progress, .table-progress progress { width: 100%; accent-color: var(--accent); }
.table-badge { display: inline-block; border: 1px solid var(--badge-line); border-radius: var(--rich-radius-pill); padding: .1rem .45rem; }
.table-image { display: block; width: 3.5rem; height: 3.5rem; object-fit: cover; border-radius: var(--rich-radius-xs); }
.table-image-missing, .action-note { color: var(--subtle); font-size: var(--rich-fs-xs); }
/* A bare action is a button the static page cannot press: it keeps the live button's look (a flat
   filled or gray button on screen, outlined in print) and its options sit close together as one set. */
.action-pill { display: inline-flex; align-items: center; min-height: 44px; box-sizing: border-box; padding: .55rem 1.15rem; border: 0; border-radius: 11px; background: color-mix(in srgb, var(--text) 9%, transparent); color: var(--text); font-size: 1rem; font-weight: 500; line-height: 1.25; }
.block-action-option .action-note { margin: .35rem 0 0; }
.action-description { margin: 0 0 .5rem; color: var(--muted); font-size: var(--rich-fs-sm); }
.block-action-option + .block-action-option { margin-top: calc(var(--rich-density-block-gap) * -.5); }
@media screen {
  .action-pill.primary { background: var(--accent); color: var(--surface); }
}
/* Picture cards, list rows, empty states and the focus callout (data_table layouts). */
.table-badge-pill, .layout-tile, .block-callout.card-variant-focus { --tone-fg: var(--label); --tone-bg: var(--soft); }
:is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-positive { --tone-fg: var(--positive); --tone-bg: color-mix(in srgb, var(--positive) 14%, var(--surface-raised)); }
:is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-warning { --tone-fg: var(--warning); --tone-bg: color-mix(in srgb, var(--warning) 16%, var(--surface-raised)); }
:is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-critical { --tone-fg: var(--danger); --tone-bg: color-mix(in srgb, var(--danger) 12%, var(--surface-raised)); }
:is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-info { --tone-fg: var(--accent); --tone-bg: color-mix(in srgb, var(--accent) 12%, var(--surface-raised)); }
.table-cards, .table-list { margin: 0; padding: 0; list-style: none; }
.table-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr)); gap: var(--rich-space-4); }
.rich-item-list { margin: 0; padding: 0; list-style: none; border: 1px solid var(--line); border-radius: var(--rich-radius-sm-plus); background: var(--surface-raised); }
/* Rows and groups are block boxes: WeasyPrint lays out a flex container that spans
   pages again at every page break, which made a board of ~120 rows exceed the PDF
   render deadline. */
.rich-item-list li { display: block; padding: .7rem 1rem; border-top: 1px solid var(--rich-line); }
.rich-item-list li:first-child { border-top: 0; }
.rich-item-head, .rich-item-note, .rich-item-meta { display: block; }
.rich-item-note, .rich-item-meta { margin-top: .15rem; }
.rich-item-head > span + span { margin-left: .4rem; }
.rich-item-title { font-weight: 550; }
.rich-item-priority { display: inline-block; width: 14px; height: 14px; vertical-align: -2px; }
.rich-item-priority svg { display: block; }
@media screen {
  .rich-item-priority svg rect, .rich-item-priority svg circle { fill: var(--text); }
  .rich-item-priority.priority-urgent svg rect, .rich-item-priority.priority-urgent svg circle { fill: var(--danger); }
  .rich-item-priority.priority-urgent svg .mark { fill: var(--surface); }
}
.rich-item-source-icon { margin-right: .25em; }
/* A service's own mark is drawn for a light ground: a white tile in every theme. */
.rich-item-source-image { width: 16px; height: 16px; padding: 1px; margin-right: .3em; vertical-align: -3px; border-radius: 4px; background: white; object-fit: contain; }
span.rich-item-source-image { display: inline-block; box-sizing: border-box; background-size: contain; background-repeat: no-repeat; background-position: center; background-origin: content-box; }
.rich-item-note { font-size: var(--rich-fs-sm); opacity: .85; }
.rich-item-verbs { display: block; margin-top: .35rem; }
.rich-item-verb { display: inline-block; margin-right: .35rem; padding: .1rem .55rem; border-radius: 999px; background: var(--surface-muted, var(--rich-line)); font-size: var(--rich-fs-xs); font-weight: 600; }
.rich-item-badge { color: var(--text); font-weight: 600; }
.rich-item-meta { color: var(--rich-muted); font-size: var(--rich-fs-sm); }
.rich-item-muted { opacity: .6; }
.rich-item-group + .rich-item-group { margin-top: .5rem; }
.rich-item-column { margin-top: .75rem; }
.rich-item-column-head { display: block; padding: .35rem .25rem; font-weight: 600; }
.rich-item-column-head .rich-item-group-count { margin-left: .5rem; }
.rich-item-lane + .rich-item-lane { margin-top: 1rem; }
.rich-item-lane > summary { display: flex; align-items: center; justify-content: space-between; gap: .5rem; padding: .55rem .25rem; min-height: 44px; cursor: pointer; font-weight: 650; border-bottom: 1px solid var(--rich-line); }
.rich-item-lane > summary::-webkit-details-marker { display: none; }
.rich-item-group > summary { display: flex; align-items: center; justify-content: space-between; gap: .5rem; padding: .55rem .25rem; min-height: 44px; cursor: pointer; font-weight: 600; }
.rich-item-group > summary::-webkit-details-marker { display: none; }
.rich-item-group-count { flex: none; white-space: nowrap; color: var(--rich-muted); font-weight: 500; font-variant-numeric: tabular-nums; }
.rich-item-group-count::after { content: "›"; display: inline-block; margin-left: .5em; transition: transform .15s; }
.rich-item-group[open] .rich-item-group-count::after { transform: rotate(90deg); }
.rich-item-group-summary { display: flex; align-items: center; justify-content: space-between; gap: .5rem; padding: .55rem .25rem; min-height: 44px; font-weight: 600; }
.rich-item-group-summary .rich-item-group-count::after { content: none; }
.table-card, .table-list, .empty-state { border: 1px solid var(--line); border-radius: var(--rich-radius-sm-plus); background: var(--surface-raised); box-shadow: 0 1px 3px var(--shadow); }
.table-card { overflow: hidden; break-inside: avoid; }
.table-card-cover { position: relative; aspect-ratio: 16 / 8.5; background: var(--soft); }
.table-card-image { display: block; width: 100%; height: 100%; object-fit: cover; }
.table-card-body { display: flex; flex-direction: column; align-items: flex-start; gap: .15rem; padding: .85rem 1rem 1rem; }
.layout-title { font-size: var(--rich-fs-lg); }
.layout-subtitle { color: var(--subtle); font-size: var(--rich-fs-sm-plus); }
.layout-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(5.5rem, 1fr)); gap: .4rem; width: 100%; margin: .6rem 0 0; }
.layout-facts > div { margin: 0; padding: .4rem .55rem; border-radius: var(--rich-radius-xs); background: var(--soft); }
.layout-totals { display: flex; flex-wrap: wrap; gap: .35rem 1.25rem; margin: .75rem 0 0; font-size: var(--rich-fs-sm-plus); }
.layout-totals > div { display: flex; gap: .5rem; }
.layout-totals dt, .layout-totals dd { margin: 0; font-size: inherit; font-weight: 400; letter-spacing: normal; text-transform: none; }
.layout-facts dt { font-size: var(--rich-fs-2xs); font-weight: 400; letter-spacing: normal; text-transform: none; }
.layout-facts dd { margin: .1rem 0 0; font-size: var(--rich-fs-sm-plus); font-weight: var(--rich-fw-bold); }
.table-badge-pill { display: inline-block; align-self: flex-start; padding: .1rem .6rem; border-radius: var(--rich-radius-pill); background: var(--tone-bg); color: var(--tone-fg); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-semibold); white-space: nowrap; }
.table-badge-pill.on-cover { position: absolute; top: .65rem; left: .65rem; }
@media screen {
  .table-badge-pill.tone-neutral:not(.on-cover) { background: none; box-shadow: inset 0 0 0 1px var(--row-line); color: var(--muted); font-weight: var(--rich-fw-medium); }
  .table-badge-pill:is(.tone-critical, .tone-warning) { background: color-mix(in srgb, var(--tone-fg) 22%, var(--surface-raised)); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--tone-fg) 45%, transparent); font-weight: 700; }
}
/* A metric that fills a grid cell sizes its value to the cell; a lone inline metric sizes to its own content. */
@supports (container-type: inline-size) {
  @media screen {
    :is(.block-grid, .block-columns, .dashboard-blocks) > .block-metric { container-type: inline-size; }
    :is(.block-grid, .block-columns, .dashboard-blocks) > .block-metric .metric-value { font-size: clamp(1.5rem, 13cqi, 3rem); }
  }
}
.table-list { overflow: hidden; }
.table-list-row { display: flex; align-items: center; gap: .75rem; padding: .7rem 1rem; break-inside: avoid; }
.table-list-row + .table-list-row { border-top: 1px solid var(--row-line); }
.layout-tile, .focus-tile, .empty-state-icon { display: flex; flex: none; align-items: center; justify-content: center; border-radius: var(--rich-radius-xs); }
.layout-tile { width: 2.25rem; height: 2.25rem; background: var(--tone-bg); color: var(--tone-fg); }
.kind-tile { --hue: var(--kind-hue, var(--accent)); display: inline-flex; flex: none; align-items: center; justify-content: center; width: 1.75rem; height: 1.75rem; border-radius: var(--rich-radius-xs); background: color-mix(in srgb, var(--hue) 16%, var(--surface-raised)); color: var(--hue); font-size: .95rem; line-height: 1; }
.table-heading { display: flex; align-items: center; gap: .75rem; margin: .5rem 0 .625rem; }
.table-heading .kind-tile { width: 2.25rem; height: 2.25rem; font-size: 1.15rem; }
.table-heading > :is(h2, h3, h4) { margin: 0; font-size: 1.3rem; font-weight: 700; line-height: 1.2; }
.table-count { display: inline-flex; align-items: center; justify-content: center; min-width: 1.75rem; padding: .125rem .625rem; border-radius: 999px; background: color-mix(in srgb, var(--text) 9%, transparent); color: var(--muted); font-size: .85rem; font-weight: var(--rich-fw-semibold); font-variant-numeric: tabular-nums; }
.table-list-expandable { display: block; padding: 0; }
.table-list-expandable summary { display: flex; align-items: flex-start; gap: .75rem; padding: .7rem 1rem; cursor: pointer; list-style: none; }
.table-list-expandable summary::-webkit-details-marker { display: none; }
.table-list-expandable summary::after { content: "\\203a"; margin-inline-start: auto; align-self: center; color: var(--muted); font-size: 1.25rem; transition: transform .15s; }
.table-list-expandable details[open] summary::after { transform: rotate(90deg); }
.layout-row-text { flex: 1; min-width: 0; align-self: center; font-weight: var(--rich-fw-medium); line-height: 1.45; overflow-wrap: anywhere; }
.layout-more { display: flex; flex-direction: column; gap: .75rem; padding: 0 1rem 1rem 3.5rem; }
.layout-facts-inline { display: flex; flex-wrap: wrap; margin: 0; }
.layout-facts-inline div { display: flex; gap: .25rem; }
.layout-facts-inline dt, .layout-facts-inline dd { margin: 0; }
.layout-prose a { color: var(--accent); text-decoration: underline; text-underline-offset: .15em; }
.layout-prose { margin: 0; max-width: 46rem; white-space: pre-line; overflow-wrap: anywhere; line-height: 1.6; }
.layout-tile .tone-marker, .focus-tile .tone-marker { margin: 0; }
.layout-dot { display: block; flex: none; width: .5rem; height: .5rem; border-radius: 50%; background: currentColor; }
.layout-text { display: flex; flex: 1; flex-direction: column; min-width: 0; }
.layout-line { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .5rem; }
.layout-when { color: var(--muted); font-size: var(--rich-fs-sm-plus); white-space: nowrap; }
.empty-state { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem 1rem; padding: 1rem; break-inside: avoid; }
.empty-state-icon { width: 2.75rem; height: 2.75rem; background: color-mix(in srgb, var(--accent) 14%, var(--surface-raised)); color: var(--accent); }
@media screen { .empty-state-icon svg { stroke: currentColor; } }
.empty-state-text { flex: 1 1 14rem; min-width: 0; }
.empty-state-text > p { margin: .15rem 0 0; color: var(--muted); }
.block-callout.card-variant-focus { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem 1rem; border: 1px solid var(--tone-fg); border-radius: var(--rich-radius-sm-plus); background: var(--tone-bg); padding: 1rem 1.25rem; break-inside: avoid; }
.focus-tile { width: 2.75rem; height: 2.75rem; background: color-mix(in srgb, var(--tone-fg) 18%, transparent); color: var(--tone-fg); }
.focus-text { flex: 1 1 14rem; min-width: 0; }
.focus-text > :is(h2, h3, h4) { margin: 0; }
.focus-text > p { margin: .15rem 0 0; }
.table-phone-cards > .table-cards-phone { display: none; }
@media screen and (max-width: 639px) {
  .table-phone-cards > table { display: none; }
  .table-phone-cards > .table-cards-phone { display: block; }
}
td[data-align="center"] { text-align: center; }
td[data-align="end"] { text-align: right; }
td.emphasis-strong { font-weight: var(--rich-fw-bold); }
td.emphasis-muted { color: var(--muted); }
.status-value { display: inline-block; margin: 0 0 .8rem; border: 1px solid var(--badge-line); border-radius: var(--rich-radius-pill); padding: .2rem .55rem; color: var(--label); font-size: var(--rich-fs-2xs); font-weight: var(--rich-fw-semibold); }
.dashboard-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: var(--rich-space-3) var(--rich-space-4); margin-top: var(--rich-space-3); }
.dashboard-blocks { display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: var(--rich-space-3) var(--rich-space-4); margin-top: var(--rich-space-3); }
.dashboard-blocks > .block { min-width: 0; margin: 0; }
.dashboard-item { border-top: 1px solid var(--badge-line); padding-top: .5rem; }
.dashboard-item h3 { margin: 0; font-family: inherit; font-size: var(--rich-fs-xs); }
.dashboard-item p { margin: .25rem 0 0; }
.dashboard-value { font-size: 1.35rem; font-weight: var(--rich-fw-bold); }
.dashboard-meta { color: var(--subtle); font-size: var(--rich-fs-sm); }
.dashboard-item ul { margin: .35rem 0 0; padding-left: 1rem; font-size: var(--rich-fs-xs); }
.block-description { color: var(--muted); }
.research-sources { margin-top: 1rem; border-top: 1px solid var(--line); padding-top: .7rem; }
.research-sources h3, .semantic-list h3, .container-item > h3, .incident-checklist h3 { margin: 0 0 .45rem; color: var(--muted); font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); }
.citation-links { display: inline; margin-left: .22em; font-size: .78em; white-space: normal; }
.citation { display: inline-block; margin-right: .12em; font-weight: var(--rich-fw-semibold); text-decoration: none; }
.source-list { color: var(--text); }
.source-list p { margin: .2rem 0 0; color: var(--muted); }
.claim-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr)); gap: .9rem; }
.claim-card { border-top: 1px solid var(--badge-line); padding-top: .65rem; }
.claim-card h3 { margin: .15rem 0 .45rem; font-family: inherit; font-size: var(--rich-fs-md); }
.claim-card blockquote { margin: .6rem 0; border-left: 2px solid var(--badge-line); padding-left: .7rem; color: var(--quote); }
.claim-card blockquote footer { color: var(--muted); }
.confidence, .incident-meta, .incident-pills, .link-site, .code-language { color: var(--subtle); font-size: var(--rich-fs-xs); }
.semantic-list { margin-top: .9rem; }
.incident-timeline { margin: .8rem 0 0; padding: 0; list-style: none; }
.incident-timeline li { display: grid; grid-template-columns: 4rem 1fr; gap: .8rem; border-top: 1px solid var(--row-line); padding: .65rem 0; }
.incident-timeline li > span { color: var(--muted); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-bold); }
.incident-checklist { margin-top: .9rem; border-top: 1px solid var(--line); padding-top: .7rem; }
.incident-checklist ul { margin: 0; padding: 0; list-style: none; }
.incident-checklist li { display: grid; grid-template-columns: auto 1fr; gap: .4rem; padding: .25rem 0; }
.incident-checklist small { display: block; grid-column: 2; color: var(--subtle); }
/* Fine print in prose, as in the live viewer. */
.block-markdown small { color: var(--muted); font-size: var(--rich-fs-sm); }
.container-item { margin-top: .8rem; padding-top: .65rem; }
.container-item > .block { margin-bottom: 0; }
.accordion-item { border-bottom: 1px solid var(--row-line); padding: .5rem 0 .75rem; }
.accordion-item summary { cursor: pointer; color: var(--heading-detail); font-weight: var(--rich-fw-semibold); }
.accordion-item summary span, .accordion-item summary small { display: block; }
.accordion-item summary small { margin-top: .15rem; color: var(--subtle); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-medium); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.accordion-item[open] summary { margin-bottom: .55rem; }
.block-figure { margin-right: 0; margin-left: 0; }
.block-figure img { display: block; margin: 0 auto; }
.block-video .card-media img { display: block; width: 100%; max-width: 42rem; height: auto; border-radius: 6px; }
.block-step-timer small { display: block; color: var(--muted); font-size: var(--rich-fs-sm); font-variant-numeric: tabular-nums; }
.block-step-timer .step-timer-summary, .block-step-timer .step-timer-total { color: var(--muted); font-size: var(--rich-fs-sm); font-variant-numeric: tabular-nums; }
.block-video .video-url { display: block; color: var(--muted); font-size: var(--rich-fs-xs); overflow-wrap: anywhere; }
.block-figure figcaption, caption { margin-top: .45rem; color: var(--muted); font-size: var(--rich-fs-sm); line-height: var(--rich-lh-relaxed); text-align: left; }
.block-figure figcaption, .block-figure .figure-source { margin-top: .3rem; text-align: center; }
.block-figure figcaption strong, caption strong { color: var(--heading-detail); }
.figure-source, .data-source { margin: .35rem 0 0; color: var(--subtle); font-size: var(--rich-fs-2xs); line-height: var(--rich-lh-normal); }
.chart-description { color: var(--muted); font-size: var(--rich-fs-sm); }
.block-chart > p:not(.chart-description, .data-source) { color: var(--muted); }
.chart-visual { margin: .7rem 0; border-radius: var(--rich-radius-sm-plus); background: linear-gradient(180deg, var(--surface-raised), transparent); padding: .55rem; }
.chart-svg { display: block; width: 100%; max-height: 22rem; overflow: hidden; }
.chart-gridline { stroke: var(--row-line); stroke-width: 1; }
.chart-axis-label, .chart-axis-title, .chart-legend text, .chart-progress-value, .chart-donut-total { fill: var(--subtle); font-family: inherit; font-size: 12px; }
.chart-axis-title { fill: var(--muted); font-weight: 700; }
.chart-line { stroke-width: 3; stroke-linecap: round; stroke-linejoin: round; }
.chart-area, .chart-bar, .chart-donut-segment { stroke: none; }
.chart-range-mark line { stroke-linecap: round; }
.chart-legend-item text { font-size: 11px; }
.chart-progress-track { fill: var(--soft); }
.chart-donut-total { font-size: 18px; font-weight: 800; }
.chart-data { margin-top: .5rem; color: var(--subtle); font-size: .78rem; }
.chart-data summary { cursor: pointer; font-weight: 700; }
.sr-only { position: absolute !important; width: 1px !important; height: 1px !important; overflow: hidden !important; clip: rect(0 0 0 0) !important; white-space: nowrap !important; }
.bibliography { margin-top: 2rem; border-top: 1.5px solid var(--strong-line); padding-top: 1rem; }
.bibliography > h2 { font-family: inherit; font-size: var(--rich-fs-2xl); }
.bibliography ol { margin: 0; padding: 0; list-style: none; }
.bibliography li { display: grid; grid-template-columns: 2.4rem minmax(0, 1fr); gap: .35rem; margin: 0 0 .65rem; font-size: var(--rich-fs-sm); }
.reference-number { font-weight: var(--rich-fw-semibold); }
.citation-backrefs { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 0 .18em; margin-left: .35em; color: var(--subtle); font-size: .78em; white-space: normal; }
.citation-backref-item { display: inline-flex; white-space: nowrap; }
.citation-backref { text-decoration: none; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: .8rem 1.25rem; margin: 0; }
dt { color: var(--muted); font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); }
dd { margin: .18rem 0 0; font-weight: var(--rich-fw-semibold); }
.block-kv[data-variant="summary"] dl { grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: 0; overflow: hidden; border: 1px solid var(--line); border-radius: var(--rich-radius-sm); }
.block-kv[data-variant="summary"] dl > div { min-width: 0; padding: var(--rich-space-3) var(--rich-space-4); border-right: 1px solid var(--line); }
.block-kv[data-variant="summary"] dl > div:last-child { border-right: 0; }
.block-kv[data-variant="summary"] dl > div.tone-positive { border-top: 2px solid var(--positive); }
.block-kv[data-variant="summary"] dl > div.tone-warning { border-top: 2px solid var(--warning); }
.block-kv[data-variant="summary"] dl > div.tone-critical { border-top: 2px solid var(--danger); }
.block-timeline ol { margin: 0; padding: 0; list-style: none; }
.block-timeline li { display: grid; grid-template-columns: 4rem 1fr; gap: 1rem; border-top: 1px solid var(--row-line); padding: .75rem 0; }
.block-timeline li > span { color: var(--muted); font-size: var(--rich-fs-sm); font-weight: var(--rich-fw-bold); }
/* `steps` (block-steps modifier): a numbered-circle marker instead of the
   plain time/step label a timeline entry uses, mirroring the web
   renderer's `.rich-steps` treatment. `align-items: start` is required
   (not just relying on the span's own explicit height) because
   WeasyPrint's grid implementation stretches grid items to the row's
   cross-axis size even when the item declares an explicit height, unlike
   real browsers -- without this the circle badge renders as a stretched
   capsule instead of a circle. The web renderer additionally draws a
   connecting line between circles via an absolutely positioned pseudo-
   element; WeasyPrint does not reliably size empty absolutely-positioned
   pseudo-elements (verified via rendered PDF: an explicit 1px/1rem box
   rendered as an oversized rectangle instead), so that connector is
   intentionally omitted here -- the numbered circles alone still convey
   the sequence clearly in print. */
.block-steps li { grid-template-columns: 2.35rem 1fr; align-items: start; border-top: 0; padding-top: 0; }
.block-steps li + li { margin-top: var(--rich-space-4); }
.block-steps li > span {
  display: grid;
  /* Longhand, not the `place-items` shorthand: WeasyPrint logs
     "Ignored `place-items: center`" and falls back to default start
     alignment (number rendered top-left of the circle instead of
     centered), while it does support the longhand align-items/
     justify-items. */
  align-items: center;
  justify-items: center;
  width: 2.35rem;
  height: 2.35rem;
  border: 1px solid var(--badge-line);
  border-radius: var(--rich-radius-pill);
  background: var(--soft);
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}
.block-day-agenda { border-top: 2px solid var(--heading-detail); padding-top: 2mm; break-inside: auto; }
.agenda-now { float: right; margin: -8mm 0 0; font-weight: var(--rich-fw-bold); }
.agenda-now small { display: block; color: var(--subtle); font-size: var(--rich-fs-2xs); text-align: right; }
.agenda-all-day { display: flex; flex-wrap: wrap; gap: 2mm 4mm; margin: 2mm 0; padding: 2mm; background: var(--soft); font-size: var(--rich-fs-xs); }
.agenda-timeline { margin: 0; padding: 0; list-style: none; }
.agenda-timeline li { display: grid; grid-template-columns: 16mm 1fr; gap: 3mm; border-top: 1px solid var(--row-line); padding: 2mm 0; break-inside: avoid; }
.agenda-timeline li.next { border-left: 1mm solid var(--accent); padding-left: 2mm; }
.agenda-timeline li.current { background: var(--active-bg); }
.agenda-timeline li.past { color: var(--subtle); }
.agenda-timeline li.agenda-current-marker { display: grid; grid-template-columns: 1fr auto; align-items: center; gap: 2mm; border-top: 0; color: var(--accent); font-size: .65rem; font-weight: var(--rich-fw-bold); }
.agenda-current-marker > span { height: .25mm; background: var(--accent); }
.agenda-timeline li.free { color: var(--subtle); }
.agenda-time time, .agenda-timeline li > div > span { color: var(--subtle); font-size: var(--rich-fs-2xs); }
.agenda-location { display: inline; margin-left: .18rem; }
.agenda-range { display: inline-flex; gap: .18rem; align-items: baseline; white-space: nowrap; }
.block-day-agenda[data-variant="compact"] .agenda-timeline li { grid-template-columns: 13mm 1fr; padding: 1mm 0; }
.block-day-agenda[data-variant="list"] .agenda-timeline li { border-top: 0; border-bottom: 1px solid var(--row-line); }
.agenda-timeline li > div > small { display: block; margin-bottom: .12rem; color: var(--muted); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-label); }
.agenda-timeline p { margin: .5mm 0 0; font-size: var(--rich-fs-2xs); }
.agenda-tasks { display: grid; grid-template-columns: 24mm 1fr; gap: 3mm; border-top: 1px solid var(--row-line); padding-top: 2mm; font-size: var(--rich-fs-2xs); }
.agenda-tasks ul { display: flex; flex-wrap: wrap; gap: 1mm 4mm; margin: 0; padding: 0; list-style: none; }
.block-day-agenda footer, .agenda-empty { color: var(--subtle); font-size: var(--rich-fs-3xs); }
p, li { line-height: var(--rich-lh-loose); }
a { color: var(--accent); text-decoration-thickness: .06em; text-underline-offset: .12em; }
a:hover { text-decoration-thickness: .12em; }
a:active { color: var(--text); }
pre { max-width: 100%; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; border-radius: var(--rich-radius-xs); background: var(--code-bg); color: var(--code-text); padding: 1rem; font-size: var(--rich-fs-sm); line-height: var(--rich-lh-relaxed); }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
table { width: 100%; border-collapse: collapse; margin: .8rem 0; color: var(--text); font-size: var(--rich-fs-sm); line-height: var(--rich-lh-normal); }
th, td { border-bottom: 1px solid var(--line); padding: .45rem .5rem; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
th { border-bottom: 1.5px solid var(--strong-line); background: var(--soft); color: var(--muted); font-size: var(--rich-fs-label); font-weight: var(--rich-fw-label); }
img, svg { max-width: 100%; height: auto; }
.emoji { display: inline-block; min-width: 1.1em; height: 1.1em; vertical-align: -.16em; }
.emoji-glyph { display: inline-block; font-family: "Noto Emoji Vendored" !important; font-size: 1em; font-weight: 400; line-height: 1; white-space: nowrap; }
/* Generic (non-pulse) grid/columns/card_grid layout. Previously only the
   pulse presentation had a display:grid rule for these block types, so a
   generic multi-item grid (e.g. a metric row) rendered as a plain vertical
   stack in the static/PDF export -- the same class of bug fixed in the web
   renderer's GridBlock.svelte column-count default. An explicit author
   column count is applied as an inline `grid-template-columns` override
   (see _explicit_columns_style()), not a CSS custom property: WeasyPrint's
   grid layout crashes (`TypeError: 'FunctionBlock' object is not
   subscriptable`) on `repeat(var(...), minmax(...))`, so `var()` must never
   appear inside `repeat()`/`minmax()` here. */
.block-grid, .block-card_grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: .75rem 1rem; }
.block-presentation[data-layout="split-2-1"] > .block-grid { grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); }
.block-presentation[data-layout="split-1-2"] > .block-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); }
.block-presentation[data-layout="equal"] > .block-grid { grid-template-columns: 1fr; }
.block-columns { display: grid; grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr)); gap: .75rem 1rem; }
/* A titled grid's heading spans the whole row instead of taking the first cell.
   Print spans the known track count: WeasyPrint lays out `1 / -1` items as empty. */
/* On screen the preamble's children stay grid items, as before it existed. */
@media screen { .grid-preamble { display: contents; } }
.story { overflow-wrap:anywhere; }
.story small { font-size:.875rem; font-weight:550; }
.story :is(h2,h3,h4) { text-wrap:balance; margin:.4rem 0; font-size:1.4rem; }
.story.lead :is(h2,h3,h4) { font-size:1.85rem; }
.story.row, .block-timeline { max-width:48rem; }
.story.row.sized { display:flex; align-items:center; gap:.8rem; }
.story.row.sized > div { min-width:0; flex:1; }
.story.row.sized .card-media { flex:none; width:3.5rem; margin:0; }
.story.row.sized .story-image { width:3.5rem; height:3.5rem; object-fit:cover; border-radius:.5rem; }
.story-initial { flex:none; width:3.5rem; height:3.5rem; line-height:3.5rem; text-align:center; font-size:1.5rem; font-weight:650; border-radius:.5rem; background:var(--surface-raised); color:var(--muted); }
.story.sized:not(.row) .story-image { width:100%; max-height:18rem; object-fit:cover; }
.story.lead.sized :is(h2,h3,h4) { font-size:2.1rem; }
@media screen and (min-width:701px) { .story.lead.sized:has(.card-media) { display:block; } }
.deadline { display:block; font-size:1.2em; }
.deadline time { color:var(--tone-fg); font-size:1.45em; font-weight:700; }
@media screen and (min-width:701px) {
  .story.lead:has(.card-media) { display:grid; grid-template-columns:42% 1fr; gap:1.5rem; align-items:center; }
}
@media print {
  .grid-preamble > :last-child { margin-bottom: 0; }
  [data-print-tracks="2"] > .grid-preamble { grid-column: 1 / span 2; }
  [data-print-tracks="3"] > .grid-preamble { grid-column: 1 / span 3; }
  [data-print-tracks="4"] > .grid-preamble { grid-column: 1 / span 4; }
  /* Spans wider than the print grid are clamped, as _placed_widths assumes. */
  [data-print-tracks="2"] > :is([data-span="3"], [data-span="4"]) { grid-column: span 2; }
  [data-print-tracks="3"] > [data-span="4"] { grid-column: span 3; }
  [data-print-tracks="1"] > [data-span] { grid-column: auto; }
}
.block-grid > .block, .block-grid > .block-presentation, .block-columns > .block, .block-columns > .block-presentation, .block-card_grid > .block, .block-card_grid > .block-presentation { min-width: 0; margin-bottom: 0; }
/* Generic (non-pulse) deliverables use sans-serif throughout (h1 { font-family:
   inherit } above), matching the app shell and the web renderer's generic
   default -- serif display type is reserved for the pulse presentation's
   editorial reading mode, not applied universally. Restore it here, scoped
   to pulse only. This rule is intentionally NOT inside a media query: its
   selector specificity (class + element) already beats the plain-element
   `h1` rule inside `@media print` below, so one declaration covers both the
   static/web view and the PDF export. */
.presentation-pulse h1,
.presentation-pulse .block > h2,
.presentation-pulse .block-quote p,
.presentation-pulse .claim-card h3,
.presentation-pulse .bibliography > h2 { font-family: Georgia, "Times New Roman", serif; }
.presentation-pulse { background: var(--pulse-bg); }
.presentation-pulse .page { width: min(calc(100% - 1.25rem), 74rem); padding-top: 1rem; }
.presentation-pulse .document-header { margin-bottom: 0; padding: .65rem 0 .75rem; border-bottom: 2px solid var(--text); }
.presentation-pulse .document-header h1 { font-size: clamp(1.85rem, 4vw, 2.85rem); }
.presentation-pulse .document-header .subtitle { margin-top: .4rem; font-size: .9rem; }
.presentation-pulse .document { padding: clamp(1rem, 3vw, 2rem); box-shadow: none; }
.presentation-pulse .block { margin-bottom: 1rem; }
.presentation-pulse .block > .grid-preamble > h2 { font-family: Georgia, "Times New Roman", serif; }
.presentation-pulse .block > h2, .presentation-pulse .block > .grid-preamble > h2 { padding-top: .55rem; border-top: 1px solid var(--strong-line); font-size: 1.25rem; }
.presentation-pulse .block-grid, .presentation-pulse .block-columns, .presentation-pulse .block-card_grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: 4mm 6mm; }
.presentation-pulse .block-columns { grid-template-columns: minmax(0, 1.65fr) minmax(12rem, .85fr); }
.presentation-pulse .block-grid > .block, .presentation-pulse .block-columns > .block, .presentation-pulse .block-card_grid > .block { min-width: 0; margin-bottom: 0; }
  .presentation-pulse .block-card { padding: .8rem; }
.presentation-pulse .block-card > h2 { border: 0; padding: 0; font-size: 1.06rem; }
.presentation-pulse .block-metric { min-width: 0; margin: 0; border-radius: 0; background: transparent; box-shadow: none; border-top: 2px solid var(--strong-line); padding: .55rem 0 0; }
.presentation-pulse .metric-value { font-size: 1.5rem; }
.presentation-pulse .block-figure img { display: block; width: 100%; max-height: 88mm; object-fit: cover; }
.presentation-pulse .block-chart table { font-size: .72rem; }
.presentation-pulse .block-chart th, .presentation-pulse .block-chart td { padding: .3rem .35rem; }
.presentation-pulse .block-sources { margin-top: 1.5rem; border-top: 1.5px solid var(--strong-line); padding-top: .6rem; }
@media (max-width: 720px) {
  .page { width: 100%; padding: 0; }
  [data-span] { grid-column: auto; }
  .block-presentation[data-layout] > .block-grid { grid-template-columns: 1fr; }
  body.toc-open { overflow: hidden; }
  .document-header { margin: 0 0 1rem; padding: 0 0 .8rem; border-bottom-width: 1px; }
  .document-header nav { margin-left: auto; gap: .35rem; }
  .document { padding: 1rem; box-shadow: none; }
  .document-layout { display: block; }
  .toc-action { display: inline-grid; }
  .toc-backdrop { position: fixed; inset: 0; z-index: 19; border: 0; background: rgb(2 6 23 / .58); opacity: 0; visibility: hidden; transition: opacity .18s ease, visibility .18s; }
  .toc-backdrop.open { display: block; opacity: 1; visibility: visible; }
  .document-toc { position: fixed; top: 0; right: 0; bottom: 0; z-index: 20; width: min(22rem, calc(100% - 2.5rem)); max-height: none; overflow: auto; visibility: hidden; transform: translateX(102%); border: 0; border-left: 1px solid var(--line); background: var(--surface); padding: .75rem 1rem max(1rem, env(safe-area-inset-bottom)); box-shadow: -18px 0 44px rgb(2 6 23 / .4); transition: transform .18s ease, visibility .18s; }
  .document-toc.open { visibility: visible; transform: translateX(0); }
  .toc-drawer-header { position: sticky; top: -.75rem; z-index: 1; display: flex; min-height: 3.5rem; align-items: center; justify-content: space-between; background: var(--surface); padding: .25rem 0 .5rem; }
  .toc-title { display: none; }
  h1 { font-size: clamp(1.55rem, 7vw, 2rem); }
  .subtitle { font-size: .98rem; }
  .block-timeline li { grid-template-columns: 1fr; gap: .25rem; }
  .block-metric { display: block; margin-right: 0; }
  .layout-more { padding-left: 1rem; }
  .layout-facts-inline { display: grid; grid-template-columns: 1fr; gap: 0; overflow: hidden; border-radius: var(--rich-radius-xs); background: var(--soft); }
  .layout-facts-inline > div { justify-content: space-between; padding: .45rem .7rem; border-radius: 0; background: none; }
  .layout-facts-inline > div + div { border-top: 1px solid var(--row-line); }
  .claim-grid { grid-template-columns: 1fr; }
  .block > h2, .block > .grid-preamble > h2 { font-size: var(--rich-fs-section); }
  /* Only a hero's aside illustration gives way on a phone (the lead hero in the header, a later hero as a
     section); a card keeps its aside image and credit. */
  .document-header > div > .card-media.media-placement-aside,
  .block-section > .card-media.media-placement-aside { display: none; }
  .incident-timeline li { grid-template-columns: 1fr; gap: .25rem; }
  .bibliography li { grid-template-columns: 2rem minmax(0, 1fr); }
  table { display: block; width: 100%; max-width: 100%; overflow-x: auto; }
  .presentation-pulse .page { width: 100%; }
  .presentation-pulse .document-header { padding: 0 0 .8rem; }
  .presentation-pulse .block-columns, .presentation-pulse .block-grid, .presentation-pulse .block-card_grid { grid-template-columns: 1fr; }
  .block-card.card-variant-feature { min-height: 0; }
  /* auto-fit already collapses unconstrained grids responsively via
     minmax(min(100%, ...)); this override only matters when an author set
     an explicit --rich-columns count that would otherwise force multiple
     narrow columns on a small viewport. */
  .block-grid, .block-columns, .block-card_grid { grid-template-columns: 1fr; }
}
@page {
  size: A4;
  margin: 18mm 17mm 19mm;
  @bottom-center { content: counter(page) " / " counter(pages); color: #69747f; font-size: 8pt; }
}
@media print {
  :root { font-family: "Archivo Print", "DejaVu Sans", sans-serif; font-size: 10pt; }
  body { background: white; color: #111; overflow-wrap: normal; }
  .page { width: auto; margin: 0; padding: 0; }
  .document-header { margin-bottom: 5mm; padding: 0 0 4mm; border-bottom: .5pt solid #d8dee7; }
  .document-header nav, .action { display: none; }
  h1 { font-family: inherit; font-size: 25pt; line-height: 1.04; }
  .presentation-pulse { background:white; }
  .document-header { display:block; }
  .presentation-pulse h1 { font-family: "DejaVu Serif", Georgia, serif; }
  .subtitle { color: #333; font-size: 10.5pt; }
  .eyebrow, .badges span { color: #333; }
  .document { padding: 0; box-shadow: none; }
  .document-layout { display: block; }
  .toc-backdrop, .toc-drawer-header { display: none; }
  .document-toc { position: static; display: block; max-height: none; overflow: visible; margin: 0 0 5mm; border: 0; border-bottom: .5pt solid #d8dee7; padding: 0 0 3mm; font-size: 8pt; }
  .toc-title { display: block; margin: 0 0 2mm; color: #52627a; font-size: 8pt; text-transform: none; bookmark-level: none; }
  .document-toc li { line-height: 1.25; }
  .document-toc li > ol { border-left: .5pt solid #bbb; }
  h1 { bookmark-level: 1; }
  h2 { bookmark-level: 2; }
  h3 { bookmark-level: 3; }
  h4 { bookmark-level: 4; }
  .block { margin-bottom: 4.5mm; break-inside: auto; }
  .block > h2, h2, h3, h4 { break-after: avoid; page-break-after: avoid; orphans: 3; widows: 3; }
  .block-callout, .block-status { break-inside: avoid; border-left-color: #555; background: #f2f2f2; }
  .block-card { break-inside: avoid; }
  .action-pill { display: inline-block; padding: .5rem 1.15rem; border: 1pt solid #555; background: white; color: #111; box-shadow: none; }
  .action-pill.primary { border-width: 1.5pt; border-color: #111; background: #ececec; }
  .block-action-option { break-inside: avoid; }
  .block-action-option + .block-action-option { margin-top: -2.25mm; }
  /* WeasyPrint cannot compute a nested min() inside a track list and aborts the whole PDF. */
  .product-cards, .table-cards { grid-template-columns: repeat(auto-fill, minmax(17rem, 1fr)); }
  .block-code { break-inside: avoid; }
  .block-quote { break-inside: avoid; border-left-color: #666; }
  .claim-card, .container-item, .incident-timeline li, .incident-checklist li { break-inside: avoid; }
  details.accordion-item > * { display: block !important; }
  details.accordion-item summary { list-style: none; }
  details.accordion-item summary { margin-bottom: 1.5mm; }
  .presentation-pulse .accordion-item { margin-top: 1mm; padding: 1mm 0 2mm; break-inside: auto; }
  .presentation-pulse .accordion-item .block-card { min-height: 0; padding: 2mm 0; background: transparent; box-shadow: none; break-inside: avoid; }
  .chart-data > * { display: block !important; }
  .chart-visual { break-inside: avoid; background: #f7f7f7; }
  .chart-gridline { stroke: #bbb; }
  /* The root (non-print) chart chrome rules above use var(--subtle) /
     var(--muted), which WeasyPrint does not reliably resolve for SVG fill.
     .chart-axis-title and .chart-donut-total are added here (alongside the
     pre-existing .chart-axis-label/.chart-legend/.chart-progress-value)
     since their root rules have the same var()-based fill and would
     otherwise depend on the SVG initial fill (black) matching intent only
     by coincidence. */
  .chart-axis-label, .chart-axis-title, .chart-legend, .chart-progress-value, .chart-donut-total { fill: #333; }
  /* Belt-and-braces only: the actual fix for the progress-track background
     is an inline fill="#e4e7ea" attribute set directly in
     rich_visuals.py's SVG generation. That was necessary because this CSS
     class rule alone was verified (via direct PDF rendering) to NOT be
     applied by WeasyPrint to the <rect> -- unlike .chart-gridline, which
     does render correctly from CSS alone. The inconsistency wasn't fully
     root-caused; this rule is kept in case a future WeasyPrint version
     handles it, but do not rely on it. */
  .chart-progress-track { fill: #e4e7ea; }
  p, li { orphans: 3; widows: 3; }
  pre { break-inside: auto; white-space: pre-wrap; overflow-wrap: anywhere; background: #f2f2f2; color: #111; border: .5pt solid #bbb; }
  table { font-size: 8pt; break-inside: auto; }
  thead { display: table-header-group; }
  tfoot { display: table-footer-group; }
  tr { break-inside: avoid; page-break-inside: avoid; }
  .rich-item-list li { break-inside: avoid; }
  .rich-item-column-head, .rich-item-lane > summary { break-after: avoid; }
  .table-heading { break-after: avoid; }
  caption, figcaption { break-before: avoid; }
  .bibliography li { break-inside: avoid; font-size: 7.7pt; }
  .bibliography-dedicated { break-before: page; page-break-before: always; }
  .bibliography-compact { margin-top: 5mm; padding-top: 3mm; }
  .bibliography-compact ol { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 7mm; }
  th { background: #f1f5f9; color: #52627a; }
  /* Paper has no shadow: the metric keeps its palette fill and gets a hairline outline instead. */
  .block-metric { border: .5pt solid var(--line); }
  .presentation-pulse .block-metric { border-width: .5pt 0 0; border-top-color: var(--strong-line); }
  .metric-value { font-size: 20pt; }
  th, td { overflow-wrap: normal; word-break: normal; hyphens: none; padding: 2mm; }
  tbody tr:nth-child(even) { background: #f7f9fb; }
  table.short-table, .block:has(> table.short-table) { break-inside: avoid; }
  .block-chart { break-inside: avoid; }
  .chart-data summary { display: none !important; }
  .pdf-mermaid-image { display: block; width: 100%; max-height: 120mm; object-fit: contain; }
  .recommendation { display: block; margin-top: 1.5mm; color: #006649; font-size: 7pt; }
  tr.recommended, .product-table .recommended { background: #eaf7f1; }
  .block-callout.tone-positive, .block-callout.tone-success { border-left-color: #007457; background: #edf8f3; }
  .block-callout.tone-warning { border-left-color: #b45309; background: #fdf3e6; }
  .block-callout.tone-critical, .block-callout.tone-danger { border-left-color: #b42318; background: #fbeceb; }
  .block-quote { border-left-color: #777; background: #f2f2f2; color: #111; }
  .block-quote footer { color: #444; }
  code { font-family: "JetBrains Print", monospace; }
  .block-kv[data-variant="summary"] dl { grid-template-columns: repeat(3, minmax(0, 1fr)); break-inside: avoid; }
  .block-timeline li { padding: 2mm 0; break-inside: avoid; }
  .block-timeline li div p { margin: 1mm 0 0; }
  .block-steps li { margin-bottom: 1mm; }
  .block-kv[data-variant="summary"] dl > div[class] { padding: 3mm; border-top: 0; }
  .block-kv[data-variant="summary"] .tone-positive dd { color: #006649; }
  .block-kv[data-variant="summary"] .tone-warning dd { color: #92400e; }
  .block-kv[data-variant="summary"] .tone-critical dd { color: #ad1616; }
  .block-kv[data-variant="summary"] dt { font-size: 8pt; line-height: 1.4; }
  .block-kv[data-variant="summary"] dd { font-size: 10pt; }
  .badges { display: block; margin: 0 0 4mm; }
  .badges span { display: inline-block; margin: 0 1mm 1mm 0; font-size: 7.5pt; border-radius: 9pt; box-shadow: none; outline: none; }
  .badges .tone-success, .badges .tone-positive { color: #006649; background: #ddf7ec; }
  .badges .tone-warning { color: #92400e; background: #fff3cd; }
  .badges .tone-info { color: #005a85; background: #e0f2fe; }
  a { color: #111; text-decoration: underline; }
  a[href^="http"]::after { content: ""; }
  .presentation-pulse .document-header { margin-bottom: 4mm; padding-bottom: 3mm; }
  .presentation-pulse .document-header h1 { font-size: 22pt; }
  .presentation-pulse .block-day-agenda:first-child,
  .presentation-pulse .block-day-agenda:first-child > h2 { border-top: 0; padding-top: 0; }
  .presentation-pulse { font-size: 8.5pt; }
  .presentation-pulse p, .presentation-pulse li { line-height: 1.4; }
  .presentation-pulse .block-columns { grid-template-columns: minmax(0, 1.55fr) minmax(42mm, .8fr); gap: 5mm; }
  .presentation-pulse .block-grid, .presentation-pulse .block-card_grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3mm 5mm; }
  /* Generic (non-pulse) equivalent of the pulse override above. WeasyPrint's
     grid layout does not implement `repeat(auto-fit, ...)` track sizing (it
     lays every item out in a single column regardless of available width),
     so the auto-fit rule earlier in this stylesheet only works for the
     static/web HTML view. An explicit author column count (inline style)
     still wins over this. */
  .block-grid, .block-card_grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3mm 5mm; }
  .block-columns { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3mm 5mm; }
  .presentation-pulse .dashboard-blocks { display: grid; grid-template-columns: repeat(4, minmax(28mm, 1fr)); gap: 3mm; }
  /* Charts take the whole row; a 4-up cell would shrink their text (_child_widths). */
  .presentation-pulse .dashboard-blocks > :is(.block-chart, .block-presentation-chart) { grid-column: 1 / span 4; }
  .presentation-pulse .dashboard-blocks > .block-metric { display: block; min-width: 0; width: auto; margin: 0; padding: 2mm 2.5mm; }
  .presentation-pulse .dashboard-blocks .metric-value { display: block; }
  .presentation-pulse .dashboard-blocks .metric-value { overflow-wrap: normal; word-break: normal; }
  .presentation-pulse .block { margin-bottom: 2mm; }
  .presentation-pulse .block > h2, .presentation-pulse .block > .grid-preamble > h2 { font-size: 12.5pt; }
  .presentation-pulse .block-figure, .presentation-pulse .block-chart, .presentation-pulse .block-metric { break-inside: avoid; }
  .presentation-pulse .card-media img { width: 100%; height: auto; max-height: 32mm; aspect-ratio: 16 / 9; object-fit: cover; }
  .presentation-pulse .block-chart, .block-card.story { break-inside: avoid; }
  .block-card_grid:has(.story) { display:block; }
  .block-card.story { display:block; overflow:visible; margin:0 0 4mm; }
  .block-card.story .card-media { margin:0 0 2mm; width:100%; }
  .block-card.story .card-media img { width:100%; height:52mm; object-fit:cover; }
  .block-card.story.secondary:has(.card-media) { display:flex; align-items:flex-start; }
  .block-card.story.secondary .card-media { flex:none; width:45mm; margin:0 4mm 0 0; }
  .block-card.story.secondary .card-media img { height:30mm; }
  .block-card.story.secondary > div:last-child { min-width:0; flex:1; }
  .block-card.story.row.sized { display:flex; margin:0 0 2mm; }
  .block-card.story.row.sized .card-media { width:12mm; margin:0 3mm 0 0; }
  .block-card.story.row.sized .story-image { width:12mm; height:12mm; }
  .story-initial { width:12mm; height:12mm; line-height:12mm; margin-right:3mm; font-size:12pt; }
  .block-card.story :is(h2,h3,h4) { font-size:13pt; }
  .story small { font-size:9pt; }
  .block, .block a, .bibliography a { overflow-wrap:anywhere; }
  /* Print charts are drawn at their column's pixel size (_render_chart); a tight
     height clamp would scale their axis text down again. The page-height cap only
     shrinks charts taller than a page, such as progress charts with many rows. */
  .chart-svg, .presentation-pulse .block-chart .chart-svg { max-height: 230mm; }
  /* Grids too narrow for readable charts print as one column (_print_stacks). */
  .block-grid[data-print-stack], .block-columns[data-print-stack], .block-card_grid[data-print-stack] { grid-template-columns: minmax(0, 1fr) !important; }
  [data-print-stack] > [data-span] { grid-column: auto; }
  .presentation-pulse .block-chart table { font-size: 6.8pt; }
  .presentation-pulse .bibliography-compact { margin-top: 3mm; padding-top: 2mm; }
  .presentation-pulse .bibliography-compact > h2 { margin-bottom: 2mm; font-size: 11pt; }
  .presentation-pulse .bibliography-compact ol { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 6mm; }
  .presentation-pulse .bibliography-compact li { margin-bottom: 1.5mm; font-size: 6.8pt; line-height: 1.32; }
  /* WeasyPrint has neither auto-fill tracks, color-mix nor box-shadow: two columns, literal tints, borders. */
  .table-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3mm; }
  .table-card, .table-list, .empty-state { box-shadow: none; border: .5pt solid #bbb; }
  .table-badge-pill, .layout-tile, .block-callout.card-variant-focus { --tone-fg: #333; --tone-bg: #eef1f3; }
  :is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-positive { --tone-fg: #006649; --tone-bg: #e3f3ea; }
  :is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-warning { --tone-fg: #92400e; --tone-bg: #fdf3e6; }
  :is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-critical { --tone-fg: #ad1616; --tone-bg: #fbeceb; }
  :is(.table-badge-pill, .layout-tile, .block-callout.card-variant-focus).tone-info { --tone-fg: #005a85; --tone-bg: #e0f2fe; }
  .block-callout.card-variant-focus { border: .5pt solid var(--tone-fg); background: var(--tone-bg); }
  .focus-tile { background: transparent; border: .5pt solid var(--tone-fg); }
  .empty-state-icon { background: #e8f4f8; }
  .layout-facts dt { font-size: 7pt; }
  .table-card-body { padding: 2.5mm 3mm 3mm; }
}
"""
