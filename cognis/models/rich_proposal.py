"""The `proposal` and `work_list` Rich blocks (docs/specs/work-board-v2.md §11).

Both are generic platform blocks: a proposal lists suggested actions the reader confirms
with one declared action, and a work list shows the live work this document started. Neither
knows what the actions do or which app uses it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    TypeAdapter,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from cognis.models.rich_data import NAME_PATTERN, Binding, Definition, Query

PROPOSAL_MAX_ROWS = 200
# The columns a proposal row uses; query rows may carry others (`SELECT *`).
PROPOSAL_ROW_KEYS = (
    "n",
    "group",
    "kind",
    "title",
    "meta",
    "mode",
    "selected",
    "result",
    "reason",
    "proposal_id",
)
PROPOSAL_RESULTS = ("pending", "done", "failed", "waiting")


class ProposalRow(Definition):
    """One proposed action. `n` identifies it within its proposal."""

    n: int = Field(ge=0, le=1_000_000)
    title: str = Field(min_length=1, max_length=500)
    group: str | None = Field(default=None, max_length=120)
    # Opaque to the block: what the action does belongs to the app.
    kind: str | None = Field(default=None, max_length=64)
    meta: str | None = Field(default=None, max_length=500)
    mode: Literal["auto", "ask"] = "ask"
    selected: bool = True
    result: Literal["pending", "done", "failed", "waiting"] | None = None
    reason: str | None = Field(default=None, max_length=1000)
    # What Apply and Dismiss send; every row of a proposal carries the same one.
    proposal_id: str = Field(min_length=1, max_length=128, pattern=r"\S")


class ProposalBlock(Definition):
    """Proposed actions with a toggle each and one Apply that runs a declared action."""

    type: Literal["proposal"]
    id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")
    description: str | None = Field(default=None, max_length=500)
    rows: list[ProposalRow] | Binding | Query = Field(
        description=(
            "Rows n, title, proposal_id (the same on every row) and optional group, kind, meta, "
            "mode (auto|ask), selected, result (pending|done|failed|waiting), reason; or "
            "{bind} / {query} yielding them."
        )
    )
    apply: str = Field(pattern=NAME_PATTERN)
    dismiss: str | None = Field(default=None, pattern=NAME_PATTERN)
    # The shared empty state ({title, body, run}), checked by the block validator.
    empty: dict[str, str] | None = None

    @field_validator("rows", mode="wrap")
    @classmethod
    def name_the_failing_branch(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        """Report the error of the form the author wrote, not one per union member."""
        try:
            return handler(value)
        except ValidationError as exc:
            branch = (
                "list"
                if isinstance(value, list)
                else "Binding"
                if isinstance(value, dict) and "bind" in value
                else "Query"
            )
            errors = [
                e for e in exc.errors() if str(e["loc"][:1] and e["loc"][0]).startswith(branch)
            ]
            error = (errors or exc.errors())[0]
            where = ".".join(str(part) for part in error["loc"][1:])
            raise ValueError(f"{where + ': ' if where else ''}{error['msg']}") from exc

    @field_validator("rows", mode="after")
    @classmethod
    def check_rows(cls, value: Any) -> Any:
        if isinstance(value, list):
            _check_rows(value)
        return value


class WorkListFilter(Definition):
    agent: str | None = Field(default=None, min_length=1, max_length=128)
    # Only work started on a row of the document's item lists (the origin anchor names the
    # verb and the row), not the runs of its schedules and buttons.
    items: bool = Field(default=False, exclude_if=lambda value: not value)
    # The groups to show; every group without it.
    states: list[Literal["waiting", "running", "queued", "done", "failed"]] | None = Field(
        default=None, min_length=1, max_length=5
    )

    @model_validator(mode="after")
    def keeps_something(self) -> WorkListFilter:
        if not (self.agent or self.items or self.states):
            raise ValueError("filter needs agent, items or states")
        return self


class WorkListBlock(Definition):
    """Live work this document or its app started, grouped by state."""

    type: Literal["work_list"]
    id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")
    description: str | None = Field(default=None, max_length=500)
    limit: Annotated[int, Field(ge=1, le=50)] | None = Field(
        default=None, description="At most this many items per state group."
    )
    filter: WorkListFilter | None = None
    # Which column of the page's `item_filter` each fact of the work stands for, so the page's
    # search and filters narrow this block too. A filter on any other column leaves it out.
    filter_columns: (
        dict[
            Literal["title", "agent", "verb", "key"],
            Annotated[str, Field(min_length=1, max_length=128)],
        ]
        | None
    ) = None
    empty: dict[str, str] | None = None
    # Without any work the block shows nothing at all, not its empty state.
    hide_when_empty: bool = Field(default=False, exclude_if=lambda value: not value)


def _check_rows(rows: list[ProposalRow]) -> None:
    if len(rows) > PROPOSAL_MAX_ROWS:
        raise ValueError(f"rows must hold at most {PROPOSAL_MAX_ROWS} rows")
    numbers = [row.n for row in rows]
    if len(set(numbers)) != len(numbers):
        raise ValueError("row n must be unique")
    if len({row.proposal_id for row in rows}) > 1:
        raise ValueError("rows must belong to one proposal_id")


_ROWS_ADAPTER = TypeAdapter(list[ProposalRow])


def resolve_proposal_rows(rows: Any) -> list[dict[str, Any]] | None:
    """Project evaluated rows to the proposal's columns and check them like literal rows.

    Query rows may carry other columns and NULLs, which are dropped; a value of the wrong
    shape raises, so the block fails instead of showing rows nobody can apply.
    """
    if rows is None:
        return None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("proposal rows must be a list of rows")
    projected = [
        {key: row[key] for key in PROPOSAL_ROW_KEYS if row.get(key) is not None} for row in rows
    ]
    parsed = _ROWS_ADAPTER.validate_python(projected)
    _check_rows(parsed)
    return [row.model_dump(exclude_unset=True) for row in parsed]
