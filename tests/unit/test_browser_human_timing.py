"""Human-like timing: seeded distributions, floors, caps and the ``off`` passthrough."""

from __future__ import annotations

import random
import statistics

import pytest

from cognis.tools.executor.browser.human_timing import (
    HumanTiming,
    intensity_from_metadata,
    jittered,
    normalize_intensity,
)

SAMPLES = 4000


def _timing(intensity: str, seed: int = 7) -> HumanTiming:
    return HumanTiming(intensity, rng=random.Random(seed))


def test_off_is_an_exact_passthrough() -> None:
    timing = _timing("off")

    assert not timing.enabled
    assert timing.delay("dwell_before_read") == 0.0
    assert timing.delay("think_before_action") == 0.0
    assert timing.interval("between_queries", 3.0) == 3.0
    assert timing.interval("cooldown", 1800.0) == 1800.0
    assert timing.interval("idle_close", 900.0) == 900.0


def test_query_interval_never_drops_below_the_configured_minimum() -> None:
    timing = _timing("normal")

    samples = [timing.interval("between_queries", 3.0) for _ in range(SAMPLES)]

    assert min(samples) >= 3.0
    assert max(samples) <= 3.0 * 4  # at most three extra floors at normal
    # Right-skewed: a typical gap is a little over the floor, the mean is
    # pulled up by occasional long pauses.
    median = statistics.median(samples)
    assert 3.3 < median < 4.5
    assert statistics.mean(samples) > median
    assert sum(sample > 6.0 for sample in samples) > SAMPLES * 0.02


@pytest.mark.parametrize(("kind", "base"), [("cooldown", 1800.0), ("idle_close", 900.0)])
def test_cooldown_and_idle_close_jitter_within_thirty_percent(kind: str, base: float) -> None:
    timing = _timing("normal")

    samples = [timing.interval(kind, base) for _ in range(SAMPLES)]  # type: ignore[arg-type]

    assert min(samples) >= base * 0.7
    assert max(samples) <= base * 1.3
    assert len({round(sample) for sample in samples}) > 100  # not a constant


def test_dwell_before_reading_is_short_skewed_and_capped() -> None:
    timing = _timing("normal")

    samples = [timing.delay("dwell_before_read") for _ in range(SAMPLES)]

    assert min(samples) > 0
    assert max(samples) <= 2.0
    assert 0.5 < statistics.median(samples) < 0.9
    assert statistics.mean(samples) > statistics.median(samples)


def test_intensity_scales_pauses() -> None:
    medians = {
        intensity: statistics.median(
            _timing(intensity).delay("think_before_action") for _ in range(SAMPLES)
        )
        for intensity in ("low", "normal", "high")
    }

    assert medians["low"] < medians["normal"] < medians["high"]


def test_seeded_sources_repeat_exactly() -> None:
    first, second = _timing("normal", seed=3), _timing("normal", seed=3)

    assert [first.delay("between_keys") for _ in range(5)] == [
        second.delay("between_keys") for _ in range(5)
    ]


async def test_pause_sleeps_through_the_injected_sleep_within_its_limit() -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    timing = HumanTiming("high", rng=random.Random(1), sleep=fake_sleep)
    off = HumanTiming("off", sleep=fake_sleep)

    limited = await timing.pause("think_before_action", limit=0.05)
    nothing = await off.pause("think_before_action")

    assert limited == 0.05
    assert nothing == 0.0
    assert slept == [0.05]


def test_jittered_stays_within_the_spread() -> None:
    rng = random.Random(5)

    samples = [jittered(10.0, rng=rng) for _ in range(SAMPLES)]

    assert 7.0 <= min(samples) < 7.5
    assert 12.5 < max(samples) <= 13.0
    assert jittered(10.0, 0.0, rng=rng) == 10.0
    assert jittered(0.0, rng=rng) == 0.0


def test_unknown_intensity_falls_back_to_normal() -> None:
    assert normalize_intensity(" HIGH ") == "high"
    assert normalize_intensity("medium") == "normal"
    assert normalize_intensity(None) == "normal"
    assert intensity_from_metadata({"web_browser_human_timing": "off"}) == "off"
    assert intensity_from_metadata({}) == "normal"
