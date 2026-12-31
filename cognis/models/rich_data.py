"""Definition-only contracts for published Rich analytics."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Annotated, Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from cognis.models.artifact import ARTIFACT_PURPOSE_PATTERN, SHARED_CONTENT_ID_PATTERN
from cognis.models.rich_live import LIVE_FORMS, is_live_block
from cognis.rendering.rich_pages import rich_block_roots

NAME_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,47}$"
ARTIFACT_PATTERN = r"^art_[0-9a-f]{32}$"
BINDABLE_FIELDS: dict[str, dict[str, bool]] = {
    "metric": {"value": True, "delta": True, "tone": True, "delta_detail": True, "sparkline": True},
    "hero": {"dek": True},
    "chart": {"series": True},
    "table": {"rows": True},
    "data_table": {"rows": True},
    "key_value": {"items": True},
    "status_grid": {"items": False},
    "markdown": {"content": True},
    "video": {"video": False, "caption": False},
    "step_timer": {"steps": True, "scale": True, "summary": True},
    "proposal": {"rows": True},
    "actions": {"copy_text": True},
    "item_filter": {"saved": True},
    **{kind: dict.fromkeys(spec.data_fields, True) for kind, spec in LIVE_FORMS.items()},
}
# The signed-in reader's email, bound only in a family tree's `home` query; empty for
# link readers. It reaches the query and nothing else in the document or its results.
VIEWER_EMAIL_PARAM = "viewer_email"
# Live block param references must name a declared text param.
FILTER_TYPES = {
    "select": "enum",
    "segmented": "enum",
    "date_range": "date_range",
    "toggle": "boolean",
    "search": "text",
}


class Definition(BaseModel):
    """Strict definition, without controller or evaluated state."""

    model_config = ConfigDict(extra="forbid", strict=True)


class Binding(Definition):
    bind: str = Field(min_length=1, max_length=8192)


class Query(Definition):
    query: str = Field(min_length=1, max_length=16384)


class DataSource(Definition):
    artifact: str = Field(pattern=ARTIFACT_PATTERN)
    pinned: str | None = Field(default=None, pattern=ARTIFACT_PATTERN)


ParamScope = Literal["document", "page"]


def _scope_field() -> Any:
    return Field(
        default="document",
        exclude_if=lambda value: value == "document",
        description=(
            "Where the reader's value is remembered: one value for the whole document, or "
            "one per document page (a filter that each page keeps for itself)."
        ),
    )


class EnumParameter(Definition):
    """Choices are literal, bound, or the rows of a query (``value`` and optional ``label``)."""

    type: Literal["enum"]
    history: bool = Field(default=False, strict=True)
    scope: ParamScope = _scope_field()
    multiple: bool = False
    options: list[str | int | float] | Binding | Query
    default: str | int | float | list[str | int | float] | None = None
    transient: bool = Field(
        default=False,
        exclude_if=lambda value: value is False,
        description=(
            "Navigation such as the shown week: kept in the URL but not among the reader's "
            "remembered filters; unlike history, a choice adds no back step."
        ),
    )


# Calendar presets resolved in the document timezone, with the longest span each
# can cover. `this_*` periods end at the start of tomorrow, like `last_N_days`.
CALENDAR_DATE_PRESETS: dict[str, int] = {
    "today": 1,
    "this_week": 7,
    "last_week": 7,
    "this_month": 31,
    "last_month": 31,
    "this_year": 366,
    "last_year": 366,
}
LAST_DAYS_PRESET = re.compile(r"last_([1-9][0-9]{0,3})_days")


def date_preset_span(value: str) -> int | None:
    """Return the longest span of a date range preset, or None when unknown."""
    if value in CALENDAR_DATE_PRESETS:
        return CALENDAR_DATE_PRESETS[value]
    match = LAST_DAYS_PRESET.fullmatch(value)
    return int(match[1]) if match else None


class DateRangeParameter(Definition):
    type: Literal["date_range"]
    default: str | list[str]
    scope: ParamScope = _scope_field()
    max_span_days: int = Field(ge=1, le=3660)
    presets: list[str] | None = Field(default=None, min_length=1, max_length=12)
    transient: bool = Field(
        default=False,
        exclude_if=lambda value: value is False,
        description=(
            "Navigation such as the shown day: kept in the URL but not among the reader's "
            "remembered filters; a change keeps the current data shown while it loads."
        ),
    )

    @model_validator(mode="after")
    def check_presets(self) -> DateRangeParameter:
        named = [self.default] if isinstance(self.default, str) else []
        for value in [*named, *(self.presets or [])]:
            span = date_preset_span(value)
            if span is None:
                raise ValueError(
                    f"unknown date range preset {value!r}; use last_N_days or one of "
                    + ", ".join(CALENDAR_DATE_PRESETS)
                )
            if span > self.max_span_days:
                raise ValueError(f"date range preset {value!r} exceeds max_span_days")
        if self.presets is not None and len(set(self.presets)) != len(self.presets):
            raise ValueError("date range presets must be distinct")
        return self


class NumberDefinition(Definition):
    """Bounds shared by number parameters and number action inputs."""

    type: Literal["number"]
    min: float = Field(allow_inf_nan=False)
    max: float = Field(allow_inf_nan=False)


class NumberParameter(NumberDefinition):
    default: float = Field(allow_inf_nan=False)
    scope: ParamScope = _scope_field()

    @model_validator(mode="after")
    def check_bounds(self) -> NumberParameter:
        if not self.min <= self.default <= self.max:
            raise ValueError("default must be within min and max")
        return self


class BooleanParameter(Definition):
    type: Literal["boolean"]
    default: bool = False
    scope: ParamScope = _scope_field()


class TextDefinition(Definition):
    """Length bound shared by text parameters and text action inputs."""

    type: Literal["text"]
    max_length: int = Field(ge=1, le=2048)


class TextParameter(TextDefinition):
    default: str = ""
    scope: ParamScope = _scope_field()
    transient: bool = Field(
        default=False,
        exclude_if=lambda value: value is False,
        description=(
            "Navigation state such as the selected person: kept in the URL but not among the "
            "reader's remembered filters; a change keeps the current data shown while it loads."
        ),
    )

    @model_validator(mode="after")
    def check_length(self) -> TextParameter:
        if len(self.default) > self.max_length:
            raise ValueError("default exceeds max_length")
        return self


Parameter = Annotated[
    EnumParameter | DateRangeParameter | NumberParameter | BooleanParameter | TextParameter,
    Field(discriminator="type"),
]
PARAMETER_ADAPTER: TypeAdapter[Parameter] = TypeAdapter(Parameter)


def field_definition(value: Any, *, sql: bool = True) -> Binding | Query | None:
    """Validate a tagged field, or return None for an ordinary literal."""
    if not isinstance(value, dict) or not ({"bind", "query"} & value.keys()):
        return None
    if "bind" in value:
        return Binding.model_validate(value)
    if not sql:
        raise ValueError("this field supports bind, not query")
    return Query.model_validate(value)


def block_definitions(block: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield every stored bind/query definition of one block with its field path.

    Bindable fields are keyed by their name; custom block data by `data.<name>`.
    """
    for key in BINDABLE_FIELDS.get(block.get("type", ""), {}):
        definition = block.get(key)
        if isinstance(definition, dict) and {"bind", "query"} & definition.keys():
            yield key, definition
        elif block.get("type") == "step_timer" and key == "scale" and isinstance(definition, dict):
            value = definition.get("value")
            if isinstance(value, dict) and "bind" in value:
                # The input may bind only value, but the result replaces the whole scale.
                yield key, value
    data = block.get("data")
    if block.get("type") == "custom" and isinstance(data, dict):
        for name, definition in data.items():
            if isinstance(definition, dict):
                yield f"data.{name}", definition


def linkable_parameter(payload: dict[str, Any], name: Any) -> bool:
    """Whether a row link may set this param: a declared text or single-select enum param.

    For an enum the viewer offers the link only on rows whose value is one of the
    param's current options.
    """
    params = payload.get("params")
    parameter = params.get(name) if isinstance(params, dict) and isinstance(name, str) else None
    if not isinstance(parameter, dict):
        return False
    return parameter.get("type") == "text" or (
        parameter.get("type") == "enum" and parameter.get("multiple", False) is False
    )


LINK_PARAMETER = "a declared text param or single-select enum param"


def validate_data_contract(payload: dict[str, Any]) -> None:
    """Validate sources, parameters and control references without reading data."""
    from cognis.models.deliverable import RichPayloadValidationError

    def fail(path: str, expected: str) -> None:
        raise RichPayloadValidationError(
            reason="invalid_rich_data_definition", path=path, expected=expected
        )

    for key, cap, adapter in (
        ("data_sources", 16, DataSource.model_validate),
        ("params", 24, PARAMETER_ADAPTER.validate_python),
    ):
        values = payload.get(key, {})
        if not isinstance(values, dict) or len(values) > cap:
            fail(f"$.{key}", f"object with at most {cap} named definitions")
        for name, value in values.items():
            if not isinstance(name, str) or re.fullmatch(NAME_PATTERN, name) is None:
                fail(f"$.{key}", "bounded identifiers matching " + NAME_PATTERN)
            try:
                parsed = adapter(value)
                if (
                    isinstance(parsed, EnumParameter)
                    and parsed.history
                    and (parsed.multiple or not isinstance(parsed.options, list | Query))
                ):
                    raise ValueError(
                        "history requires a single-choice enum with literal or query options"
                    )
                if (
                    isinstance(parsed, EnumParameter)
                    and isinstance(parsed.options, list)
                    and (
                        len(parsed.options) > 2000
                        or any(
                            isinstance(item, str) and len(item) > 2048 for item in parsed.options
                        )
                    )
                ):
                    raise ValueError("enum options exceed bounds")
            except ValueError as exc:
                fail(f"$.{key}.{name}", str(exc))
    timezone = payload.get("timezone", "UTC")
    try:
        if not isinstance(timezone, str) or len(timezone) > 64:
            raise ValueError
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        fail("$.timezone", "IANA timezone")

    def validate_when(rule: Any, path: str, *, page: bool = False, query: bool = False) -> None:
        if not isinstance(rule, dict) or not payload.get("data_sources"):
            fail(path, "condition in a live document")
        # A query condition (one row, one boolean `value` column) decides pages and the
        # top-level blocks of a page; nested blocks follow a param only.
        if (page or query) and "query" in rule:
            try:
                Query.model_validate(rule)
            except ValueError as exc:
                fail(path, str(exc))
            return
        name = rule.get("param")
        definition = payload.get("params", {}).get(name) if isinstance(name, str) else None
        if definition and set(rule) == {"param", "equals"}:
            if page and definition.get("type") == "boolean" and isinstance(rule["equals"], bool):
                return
            if (
                definition.get("type") == "enum"
                and not definition.get("multiple")
                and isinstance(definition.get("options"), list)
                and not isinstance(rule["equals"], bool)
                and rule["equals"] in definition["options"]
            ):
                return
        fail(path, "single-choice enum param and matching literal equals")

    for index, page in enumerate(payload.get("pages", [])):
        if "when" in page:
            if not index:
                fail("$.pages[0].when", "unconditional first page")
            validate_when(page["when"], f"$.pages[{index}].when", page=True)
        if "repeat" in page:
            path = f"$.pages[{index}].repeat"
            rule = page["repeat"]
            if not index or "when" in page:
                fail(path, "repeat on a later page without when")
            if not isinstance(rule, dict) or set(rule) != {"query", "param"}:
                fail(path, "query and param")
            if not payload.get("data_sources"):
                fail(path, "repeat in a live document")
            try:
                Query.model_validate({"query": rule["query"]})
            except ValueError as exc:
                fail(f"{path}.query", str(exc))
            if not linkable_parameter(payload, rule["param"]):
                fail(f"{path}.param", LINK_PARAMETER)

    roots = {path for _, path in rich_block_roots(payload)}

    def visit(blocks: list[dict[str, Any]], path: str) -> None:
        for index, block in enumerate(blocks):
            block_path = f"{path}[{index}]"
            kind = block.get("type", "")
            if "when" in block:
                validate_when(block["when"], f"{block_path}.when", query=path in roots)
            if kind == "data_table" and not (
                isinstance(block.get("row_key"), str) and 0 < len(block["row_key"]) <= 128
            ):
                fail(f"{block_path}.row_key", "declared row key column (1–128 characters)")
            if kind == "data_table" and isinstance(block.get("columns"), list):
                priorities = []
                for column_index, column in enumerate(block.get("columns", [])):
                    if isinstance(column, dict) and "image_purpose" in column:
                        purpose = column["image_purpose"]
                        if (
                            column.get("format") != "image"
                            or not isinstance(purpose, str)
                            or ARTIFACT_PURPOSE_PATTERN.fullmatch(purpose) is None
                            or purpose == "action_input"
                        ):
                            fail(
                                f"{block_path}.columns[{column_index}].image_purpose",
                                "artifact purpose (lowercase identifier) on a format image "
                                "column; action uploads need no purpose",
                            )
                    if isinstance(column, dict) and "priority" in column:
                        priority = column["priority"]
                        if type(priority) is not int or priority not in (1, 2, 3):
                            fail(
                                f"{block_path}.columns[{column_index}].priority",
                                "1 (phone and desktop), 2 (desktop), or 3 (detail only)",
                            )
                        priorities.append(priority)
                if priorities and 1 not in priorities:
                    fail(f"{block_path}.columns", "at least one priority 1 column")
            if kind == "data_table" and "detail_columns" in block:
                keys = block["detail_columns"]
                declared = {
                    column.get("key")
                    for column in block.get("columns") or []
                    if isinstance(column, dict)
                }
                if not (
                    isinstance(keys, list)
                    and 0 < len(keys) <= 64
                    and all(isinstance(key, str) and key in declared for key in keys)
                    and len(set(keys)) == len(keys)
                ):
                    fail(
                        f"{block_path}.detail_columns",
                        "1–64 unique keys of declared columns, in display order; to show a "
                        "field only in the expanded row, declare it as a column with "
                        "priority 3",
                    )
            if kind == "data_table" and isinstance(block.get("columns"), list):
                for column_index, column in enumerate(block["columns"]):
                    link = column.get("link") if isinstance(column, dict) else None
                    if link is None:
                        continue
                    if not (
                        isinstance(link, dict)
                        and set(link) == {"param", "value"}
                        and linkable_parameter(payload, link["param"])
                        and isinstance(link["value"], str)
                        and 0 < len(link["value"]) <= 128
                    ):
                        fail(
                            f"{block_path}.columns[{column_index}].link",
                            f"{{param, value}}: {LINK_PARAMETER}, and the row column whose "
                            "value a click sets it to",
                        )
            if is_live_block(block):
                if not payload.get("data_sources"):
                    fail(block_path, f"declared data_sources for {kind}")
                for field in LIVE_FORMS[kind].param_fields:
                    name = block.get(field)
                    if name is None:
                        continue
                    parameter = payload.get("params", {}).get(name)
                    if not parameter or parameter["type"] != "text":
                        fail(f"{block_path}.{field}", "declared text parameter")
                if (
                    kind in {"calendar", "gallery"}
                    and block.get("link")
                    and not linkable_parameter(payload, block["link"]["param"])
                ):
                    fail(f"{block_path}.link.param", LINK_PARAMETER)
                if kind == "map":
                    from cognis.models.rich_map import map_links

                    page_ids = {item.get("id") for item in payload.get("pages", [])}
                    for suffix, link in map_links(block):
                        if not linkable_parameter(payload, link.get("param")):
                            fail(f"{block_path}.{suffix}.param", LINK_PARAMETER)
                        if link.get("page") is not None and link["page"] not in page_ids:
                            fail(f"{block_path}.{suffix}.page", "id of a page of this document")
                    if "select_param" in block:
                        selection = payload["params"].get(block["select_param"]) or {}
                        if not linkable_parameter(payload, block["select_param"]):
                            fail(f"{block_path}.select_param", LINK_PARAMETER)
                        # Closing the popup clears the selection, so the enum needs an
                        # empty choice. Bound and query options are checked by the viewer.
                        if isinstance(selection.get("options"), list) and (
                            "" not in selection["options"]
                        ):
                            fail(
                                f"{block_path}.select_param",
                                'a text param or an enum with "" among its options',
                            )
                page = block.get("tree_page")
                if page is not None and page not in {
                    item.get("id") for item in payload.get("pages", [])
                }:
                    fail(f"{block_path}.tree_page", "id of a page of this document")
            if kind == "custom":
                # The live data controller owns data and params; it runs only with sources.
                for field in ("data", "params"):
                    if block.get(field) and not payload.get("data_sources"):
                        fail(f"{block_path}.{field}", f"declared data_sources for custom {field}")
                for name in block.get("params", []):
                    if name not in payload.get("params", {}):
                        fail(f"{block_path}.params", f"declared parameter {name!r}")
            if kind in FILTER_TYPES:
                name = block.get("param")
                parameter = payload.get("params", {}).get(name) if isinstance(name, str) else None
                if not parameter or parameter["type"] != FILTER_TYPES[kind]:
                    fail(f"{block_path}.param", f"declared {FILTER_TYPES[kind]} parameter")
            for key, value in block.items():
                if (
                    isinstance(value, dict)
                    and {"bind", "query"} & value.keys()
                    and key not in BINDABLE_FIELDS.get(kind, {})
                    # Keys of a colour map are series names, which may be "bind" or "query".
                    and key != "series_colors"
                    # A condition, checked above.
                    and key != "when"
                ):
                    fail(f"{block_path}.{key}", "literal field; binding is not supported here")
            for key in ("blocks", "children", "items"):
                children = block.get(key)
                if isinstance(children, list):
                    visit(
                        [c if isinstance(c, dict) else {} for c in children],
                        f"{block_path}.{key}",
                    )

    for blocks, path in rich_block_roots(payload):
        visit(blocks, path)


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline the finite analytics contracts for nesting in the tool schema."""
    definitions = schema.get("$defs", {})

    def inline(value: Any) -> Any:
        if isinstance(value, list):
            return [inline(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            return inline(definitions[value["$ref"].removeprefix("#/$defs/")])
        return {key: inline(item) for key, item in value.items() if key != "$defs"}

    return cast(dict[str, Any], inline(schema))


class SourceRevision(Definition):
    lineage_id: str
    artifact_id: str
    revision: int
    source_time: str


class RichDefinitionResponse(Definition):
    """Public publication fields only; no private task or conversation metadata."""

    deliverable_id: str
    title: str
    rich_payload: dict[str, Any]


class BlockData(Definition):
    """Evaluated fields with explicit failure and freshness semantics."""

    status: Literal["fresh", "empty", "stale", "failed", "unavailable"]
    fields: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    diagnostic: str | None = Field(default=None, exclude=True)
    source_time: str | None = None


# The reader-facing state of an enum whose options query failed.
OPTIONS_FAILED = "options_failed"


class PageTab(Definition):
    """One tab of a repeated page: the param value it selects and its label."""

    value: str
    label: str


class LiveTheme(Definition):
    """The accent a ``viewer_identity.theme`` query chose for this evaluation."""

    accent: str | None = None
    accent_end: str | None = None
    band_tone: Literal["light", "dark"] | None = None
    celestial: Literal["sun", "moon"] | None = None
    arc: float | None = None
    refresh_at: str | None = None
    # Why the query's row was refused; the viewer then keeps the authored accent.
    error: str | None = Field(default=None, exclude=True)


class DeliverableDataResponse(Definition):
    page_visibility: dict[str, bool] = Field(default_factory=dict)
    # The tabs of each repeated page (`pages[].repeat`), in query order.
    page_tabs: dict[str, list[PageTab]] = Field(default_factory=dict)
    # Top-level blocks with a query `when`, by evaluation address; absent means shown.
    block_visibility: dict[str, bool] = Field(default_factory=dict)
    theme: LiveTheme | None = None
    deliverable_id: str
    source_vector: dict[str, SourceRevision]
    params: dict[str, Any]
    default_params: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, list[Any]] = Field(default_factory=dict)
    # Display text per option, in the order of `options`, for options from a query
    # with a label column; null shows the value.
    option_labels: dict[str, list[str | None]] = Field(default_factory=dict)
    # Parameters whose options query failed (OPTIONS_FAILED). Their value is invalid.
    option_errors: dict[str, str] = Field(default_factory=dict)
    # Enum choices per action input, as an index into action_choice_sets.
    action_choices: dict[str, dict[str, int]] = Field(default_factory=dict)
    action_choice_sets: list[list[Any]] = Field(default_factory=list)
    # The labels of each choice set (null for a set without labels), by the same index.
    action_choice_labels: list[list[str | None] | None] = Field(default_factory=list)
    action_option_errors: dict[str, dict[str, str]] = Field(default_factory=dict)
    action_defaults: dict[str, dict[str, Any]] = Field(default_factory=dict)
    inputs: dict[str, Any] | None = None
    invalid_params: list[str] = Field(default_factory=list)
    blocks: dict[str, BlockData]
    media_manifest: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Document-wide chart colours by series key: a palette slot, or the author's
    # hue token or #rrggbb pin. The viewer resolves both against its theme.
    series_colors: dict[str, int | str] = Field(default_factory=dict)
    evaluated_at: str
    evaluator_version: str


class WatchDocument(Definition):
    view_id: str = Field(min_length=1, max_length=96)
    # Any document: a file (``art_``) has discussions too.
    deliverable_id: str = Field(pattern=r"^(?:dlv|art)_[0-9a-f]{32}$")
    mode: Literal["follow", "pinned"]
    # The reader's conversation; a managed child's output is readable only there.
    accessor_conversation_id: str | None = Field(default=None, min_length=1, max_length=128)


class WatchSharedDocument(Definition):
    """Watch the current revision of a document that a person on another instance shared."""

    view_id: str = Field(min_length=1, max_length=96)
    # An incoming item, or a document of a project that is one.
    item_id: str = Field(pattern=rf"^fit_[0-9a-f]{{32}}(?:-{SHARED_CONTENT_ID_PATTERN})?$")


class WatchSharedProject(Definition):
    """Watch a project of another instance that a person takes part in."""

    view_id: str = Field(min_length=1, max_length=96)
    item_id: str = Field(pattern=r"^fit_[0-9a-f]{32}$")


class DocumentChanged(Definition):
    type: Literal["document_changed"] = "document_changed"
    action_runs_changed: bool = False
    comments_changed: bool = False
    view_id: str
    lineage_id: str
    head_id: str | None
    heads: dict[str, str | None] = Field(default_factory=dict)
    unavailable: bool = False
