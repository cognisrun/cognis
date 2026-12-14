"""Scaling and clock text of the Rich `step_timer` block.

Mirrored by ui/src/lib/rich-step-timer.ts; both read tests/fixtures/rich_step_timer_scaling.json.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

STEP_TIMER_MAX_STEPS = 200
STEP_TIMER_MAX_SECONDS = 86_400
# Seconds the clock keeps running after the last step starts; the outer ring covers them.
STEP_TIMER_TAIL_SECONDS = 30
STEP_TIMER_DEFAULT_UNIT = "g"
STEP_TIMER_UNIT_PATTERN = r"^[^\s\d]{1,8}$"

_NUMBER = r"\d+(?:[.,]\d+)?"
# Letters and digits that continue a word, so "50 grams" is not "50 g".
_WORD = r"A-Za-z0-9_\u00C0-\u024F"


def scale_factor(scale: object) -> float:
    """Return `value / base` for a concrete scale; static fallbacks may see definitions."""
    if not isinstance(scale, Mapping):
        return 1.0
    base, value = scale.get("base"), scale.get("value")
    if not isinstance(base, int | float) or not isinstance(value, int | float):
        return 1.0
    if isinstance(base, bool) or isinstance(value, bool):
        return 1.0
    if not (0 < base <= 1_000_000 and 0 < value <= 1_000_000):
        return 1.0
    return value / base


def _round_tenth(value: float) -> float:
    # Half up like JavaScript's Math.round, so both renderers print the same digits.
    tenths = value * 10 + 0.5
    return math.floor(tenths) / 10 if math.isfinite(tenths) else value


def format_amount(value: float, decimal: str = ".") -> str:
    """Format a scaled amount with at most one decimal place."""
    rounded = _round_tenth(value)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.1f}".replace(".", decimal)


def scale_amount(value: float, factor: float) -> float:
    """Return a target scaled by `factor`, rounded to a tenth."""
    return _round_tenth(value * factor)


def scale_text(text: str, factor: float, unit: str, decimal: str = ".") -> str:
    """Scale every amount written with `unit` in `text`, ranges included.

    `50 g`, `50g`, `+50 g` and `50–60 g` scale; `1:16`, `45 s` and `50 grams` do not. A
    factor of 1 returns the text untouched.
    """
    if factor == 1:
        return text
    pattern = re.compile(
        rf"(?<![{_WORD}.,])({_NUMBER})(?:(\s*[–—-]\s*)({_NUMBER}))?(\s*)({re.escape(unit)})"
        rf"(?![{_WORD}])"
    )

    def scaled(match: re.Match[str]) -> str:
        def one(raw: str) -> str:
            return format_amount(float(raw.replace(",", ".")) * factor, decimal)

        first, separator, second, space, suffix = match.groups()
        parts = [one(first)]
        if second is not None:
            parts += [separator, one(second)]
        return "".join(parts) + space + suffix

    return pattern.sub(scaled, text)


def format_clock(seconds: float) -> str:
    """Return `m:ss`, or `h:mm:ss` from an hour on, for whole seconds."""
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def final_target(steps: Sequence[Mapping[str, Any]]) -> float | None:
    """Return the cumulative target of the last step that has one."""
    for step in reversed(steps):
        if step.get("target") is not None:
            return float(step["target"])
    return None


@dataclass(frozen=True)
class StepLine:
    """One step as export text: its label, `m:ss · target unit`, and scaled detail."""

    label: str
    meta: str
    sub: str


@dataclass(frozen=True)
class StepTimerText:
    """What exports and channels print for a step timer, scale applied."""

    summary: str
    lines: list[StepLine]
    total: str
    total_label: str


def describe_step_timer(block: Mapping[str, Any], language: str | None) -> StepTimerText:
    """Describe a `step_timer` block as plain text for static renderers."""
    decimal = "," if language == "cs" else "."
    unit = block.get("target_unit") or STEP_TIMER_DEFAULT_UNIT
    factor = scale_factor(block.get("scale"))
    raw_steps = block.get("steps")
    steps = (
        [step for step in raw_steps if isinstance(step, dict)]
        if isinstance(raw_steps, list)
        else []
    )
    lines = []
    for step in steps:
        meta = [format_clock(step.get("at", 0))]
        target = step.get("target")
        if isinstance(target, (int, float)):
            meta.append(f"{format_amount(target * factor, decimal)} {unit}")
        lines.append(
            StepLine(
                label=str(step.get("label", "")),
                meta=" · ".join(meta),
                sub=scale_text(str(step.get("sub") or ""), factor, unit, decimal),
            )
        )
    total = final_target(steps)
    pills = block.get("summary")
    return StepTimerText(
        summary=" · ".join(
            f"{pill['label']}: {pill['value']}"
            for pill in pills
            if isinstance(pill, dict) and "label" in pill and "value" in pill
        )
        if isinstance(pills, list)
        else "",
        lines=lines,
        total=f"{format_amount(total * factor, decimal)} {unit}" if total is not None else "",
        total_label="Celkem" if language == "cs" else "Total",
    )
