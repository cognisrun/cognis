"""Contract of the `step_timer` block: a guided timer for timed steps."""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    TypeAdapter,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from cognis.models.rich_data import Binding, Definition, Query
from cognis.rendering.rich_step_timer import (
    STEP_TIMER_DEFAULT_UNIT,
    STEP_TIMER_MAX_SECONDS,
    STEP_TIMER_MAX_STEPS,
    STEP_TIMER_UNIT_PATTERN,
)

STEP_KEYS = ("at", "label", "sub", "target", "end")
SUMMARY_KEYS = ("label", "value")


class Step(Definition):
    """One step: it starts `at` seconds into the run."""

    at: float = Field(
        ge=0,
        le=STEP_TIMER_MAX_SECONDS,
        allow_inf_nan=False,
        description="Start of the step in seconds from the beginning. Never scaled.",
    )
    label: str = Field(min_length=1, max_length=200, pattern=r"\S")
    sub: str | None = Field(
        default=None,
        max_length=500,
        description="Detail line. Amounts written with target_unit (50 g, 50–60 g) are scaled.",
    )
    target: float | None = Field(
        default=None,
        ge=0,
        le=1_000_000,
        allow_inf_nan=False,
        description="Cumulative amount to reach by the end of the step (what the scale shows).",
    )
    end: bool | None = Field(
        default=None, description="The finishing step (the end cue sounds when it starts)."
    )


class Scale(Definition):
    """Every target and amount in the text scale by `value / base`; times never do."""

    base: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    value: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)


class BoundScale(Definition):
    """A fixed base with a binding that yields the current value."""

    base: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    value: Binding


class Pill(Definition):
    """One summary value, such as dose, water, temperature or ratio."""

    label: str = Field(min_length=1, max_length=60, pattern=r"\S")
    value: str | int | float

    @field_validator("value")
    @classmethod
    def check_value(cls, value: str | int | float) -> str | int | float:
        if isinstance(value, str) and not 1 <= len(value) <= 60:
            raise ValueError("value must be 1 to 60 characters")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("value must be finite")
        return value


SummaryPills = Annotated[list[Pill], Field(max_length=8)]
SUMMARY_PILLS_ADAPTER: TypeAdapter[SummaryPills | None] = TypeAdapter(SummaryPills | None)


class StepTimerBlock(Definition):
    """A timer that walks through steps. `steps`, `scale` and `summary` may be bound."""

    type: Literal["step_timer"]
    title: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"\S")
    steps: list[Step] | Binding | Query = Field(
        description=(
            "Steps in time order (non-decreasing `at`), or {bind} / {query} yielding rows with "
            "at, label and optional sub, target, end."
        )
    )
    target_unit: str | None = Field(
        default=None,
        pattern=STEP_TIMER_UNIT_PATTERN,
        description=f"Unit of target and of the amounts scaled in sub text; default "
        f"{STEP_TIMER_DEFAULT_UNIT!r}.",
    )
    scale: Scale | BoundScale | Binding | Query | None = Field(
        default=None,
        description=(
            "{base, value}: targets and amounts scale by value / base. Or {bind} to a template "
            "that yields {base, value}, or put {bind} in value. A {query} yields one row "
            "with base and value."
        ),
    )
    summary: SummaryPills | Binding | Query | None = Field(
        default=None, description="Value pills shown above the clock, or {bind} / {query} rows."
    )
    span: int | None = None
    surface: str | None = None

    @field_validator("steps", "scale", "summary", mode="wrap")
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
                if isinstance(value, dict) and "query" in value
                else "BoundScale"
                if isinstance(value, dict) and isinstance(value.get("value"), dict)
                else "Scale"
            )
            # The handler's locations start at the union member, then the path inside it.
            errors = [
                e for e in exc.errors() if str(e["loc"][:1] and e["loc"][0]).startswith(branch)
            ]
            error = (errors or exc.errors())[0]
            where = ".".join(str(part) for part in error["loc"][1:])
            raise ValueError(f"{where + ': ' if where else ''}{error['msg']}") from exc

    @field_validator("steps", mode="after")
    @classmethod
    def check_steps(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        if not 1 <= len(value) <= STEP_TIMER_MAX_STEPS:
            raise ValueError(f"steps must hold 1 to {STEP_TIMER_MAX_STEPS} steps")
        if any(later.at < earlier.at for earlier, later in zip(value, value[1:], strict=False)):
            raise ValueError("steps must be in time order (non-decreasing at)")
        return value


def project_rows(rows: Any, keys: tuple[str, ...]) -> Any:
    """Keep the contract's columns of query rows, so `SELECT *` rows work; NULLs are absent."""
    if not isinstance(rows, list):
        return rows
    return [
        {key: row[key] for key in keys if row.get(key) is not None}
        if isinstance(row, dict)
        else row
        for row in rows
    ]
