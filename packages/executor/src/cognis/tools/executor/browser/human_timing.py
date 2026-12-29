"""Human-like timing for automated browser traffic.

A person does not load result pages on a fixed metronome, read a page the
instant it renders, or click a checkbox the moment it appears. Traffic from
one browser profile with perfectly regular gaps looks robot-driven, so the
browser tools draw their pauses and intervals here instead of using constants.

Pauses (``dwell_before_read``, ``think_before_action``, ``between_keys``) are
log-normal: most are short, a few are noticeably longer, and an occasional
long hesitation is mixed in. Every pause has a hard cap. Intervals stretch a
configured value: ``between_queries`` treats it as a floor and only adds time;
``cooldown`` and ``idle_close`` jitter it in both directions.

``intensity`` scales everything. ``off`` returns configured values unchanged
and pauses for zero seconds, which is the behaviour without this module.
All randomness comes from an injectable ``random.Random`` and sleeping goes
through an injectable coroutine, so tests can pin both.
"""

from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

Intensity = Literal["off", "low", "normal", "high"]
PauseKind = Literal["dwell_before_read", "think_before_action", "between_keys"]
IntervalKind = Literal["between_queries", "cooldown", "idle_close"]

INTENSITIES: tuple[Intensity, ...] = ("off", "low", "normal", "high")
DEFAULT_INTENSITY: Intensity = "normal"
DEFAULT_SPREAD = 0.3
METADATA_KEY = "web_browser_human_timing"

_SCALE: dict[Intensity, float] = {"off": 0.0, "low": 0.5, "normal": 1.0, "high": 1.7}


@dataclass(frozen=True, slots=True)
class _PauseShape:
    median_seconds: float
    sigma: float
    cap_seconds: float
    long_pause_chance: float


# Values are for ``normal``; ``_SCALE`` stretches median and cap together.
_PAUSES: dict[PauseKind, _PauseShape] = {
    "dwell_before_read": _PauseShape(0.7, 0.35, 2.0, 0.05),
    "think_before_action": _PauseShape(0.9, 0.4, 3.0, 0.08),
    "between_keys": _PauseShape(0.11, 0.35, 0.6, 0.03),
}
_LONG_PAUSE_FACTOR = (2.0, 3.5)
# Extra time on top of a ``between_queries`` floor, as a fraction of the floor.
_QUERY_EXTRA_MEDIAN = 0.25
_QUERY_EXTRA_SIGMA = 0.5
_QUERY_LONG_PAUSE_CHANCE = 0.06
_QUERY_LONG_PAUSE_EXTRA = (1.0, 2.5)
_QUERY_EXTRA_CAP = 3.0
_MAX_SPREAD = 0.5


def normalize_intensity(value: Any) -> Intensity:
    """Return a known intensity, or the default for a missing or unknown value."""
    text = str(value).strip().lower() if value is not None else ""
    for intensity in INTENSITIES:
        if text == intensity:
            return intensity
    return DEFAULT_INTENSITY


def intensity_from_metadata(metadata: Mapping[str, Any]) -> Intensity:
    """Return the configured human-timing intensity from executor runtime metadata."""
    return normalize_intensity(metadata.get(METADATA_KEY))


def jittered(value: float, spread: float = DEFAULT_SPREAD, *, rng: random.Random) -> float:
    """Return ``value`` moved by a uniform random factor within ``±spread``.

    ``spread`` is clamped to ``[0, 0.9]`` so the result stays positive.
    """
    spread = min(max(spread, 0.0), 0.9)
    if value <= 0 or spread == 0:
        return value
    return value * rng.uniform(1.0 - spread, 1.0 + spread)


class HumanTiming:
    """Source of human-like pauses and intervals for one intensity."""

    def __init__(
        self,
        intensity: Any = DEFAULT_INTENSITY,
        *,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.intensity: Intensity = normalize_intensity(intensity)
        self._scale = _SCALE[self.intensity]
        self._rng = rng or random.Random()
        self._sleep = sleep

    @property
    def enabled(self) -> bool:
        """Whether this source adds any time at all."""
        return self._scale > 0

    @property
    def rng(self) -> random.Random:
        """The random source, for callers that vary other details of a gesture."""
        return self._rng

    def delay(self, kind: PauseKind) -> float:
        """Return a pause length in seconds; always 0 when ``off``."""
        if not self.enabled:
            return 0.0
        shape = _PAUSES[kind]
        median = shape.median_seconds * self._scale
        sample = self._rng.lognormvariate(math.log(median), shape.sigma)
        if self._rng.random() < shape.long_pause_chance:
            sample *= self._rng.uniform(*_LONG_PAUSE_FACTOR)
        return min(sample, shape.cap_seconds * self._scale)

    def interval(self, kind: IntervalKind, base: float) -> float:
        """Return ``base`` seconds made human; ``base`` unchanged when ``off``.

        ``between_queries`` never returns less than ``base``. ``cooldown`` and
        ``idle_close`` jitter ``base`` by up to ``±30%`` at ``normal``.
        """
        if not self.enabled or base <= 0:
            return base
        if kind == "between_queries":
            extra = self._rng.lognormvariate(
                math.log(_QUERY_EXTRA_MEDIAN * self._scale), _QUERY_EXTRA_SIGMA
            )
            if self._rng.random() < _QUERY_LONG_PAUSE_CHANCE:
                extra += self._rng.uniform(*_QUERY_LONG_PAUSE_EXTRA) * self._scale
            return base * (1.0 + min(extra, _QUERY_EXTRA_CAP * self._scale))
        return jittered(base, min(DEFAULT_SPREAD * self._scale, _MAX_SPREAD), rng=self._rng)

    async def pause(self, kind: PauseKind, *, limit: float | None = None) -> float:
        """Sleep for one ``kind`` pause, at most ``limit`` seconds; return the time slept."""
        seconds = self.delay(kind)
        if limit is not None:
            seconds = min(seconds, max(limit, 0.0))
        if seconds > 0:
            await self._sleep(seconds)
        return seconds
