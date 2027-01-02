from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from cognis.providers.llm.model_identity import ModelIdentity, identify
from cognis.providers.llm.model_plans import (
    Offering,
    available_plans,
    compute_plan,
    newest_on_all,
    preferred,
    recommended_plan,
)


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("claude-sonnet-5-6", ModelIdentity("anthropic", "claude-sonnet", (5, 6))),
        ("anthropic/claude-sonnet-5.6", ModelIdentity("anthropic", "claude-sonnet", (5, 6))),
        ("claude-sonnet-5-6-20261015", ModelIdentity("anthropic", "claude-sonnet", (5, 6))),
        (
            "us.anthropic.claude-sonnet-5-6-20261015-v1:0",
            ModelIdentity("anthropic", "claude-sonnet", (5, 6)),
        ),
        ("claude-fable-5", ModelIdentity("anthropic", "claude-fable", (5,))),
        ("anthropic/claude-3.5-sonnet", ModelIdentity("anthropic", "claude-sonnet", (3, 5))),
        ("gpt-6.1-terra", ModelIdentity("openai", "gpt-terra", (6, 1))),
        ("openai/gpt-6.1-terra", ModelIdentity("openai", "gpt-terra", (6, 1))),
        ("gpt-6-luna", ModelIdentity("openai", "gpt-luna", (6,))),
        ("gpt-5.5", ModelIdentity("openai", "gpt", (5, 5))),
        ("openai/gpt-oss-120b", ModelIdentity("openai", "gpt-oss-120b")),
        ("qwen3:32b", ModelIdentity("unknown", "qwen3:32b")),
    ],
)
def test_identity_is_independent_of_provider_format(model_id: str, expected: ModelIdentity) -> None:
    assert identify(model_id) == expected


def test_newer_version_compares_above_older() -> None:
    assert identify("claude-fable-5-1").version > identify("claude-fable-5").version
    assert identify("claude-opus-5").version > identify("claude-opus-4-8").version


def offer(provider: str, preset: str, model: str, **entry: Any) -> Offering:
    return Offering(provider, preset, model, {"model_id": model, **entry})


CLAUDE = [
    offer("claude", "claude_code", model)
    for model in (
        "claude-haiku-4-5",
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-fable-5-2",
        "claude-mythos-5",
    )
]
CODEX = [
    offer("codex", "chatgpt", model)
    for model in ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-astra")
]


def grades(plan: str, offerings: list[Offering]) -> dict[str, tuple[str, list[tuple[str, str]]]]:
    return {
        grade: (choice.identity.key, list(choice.targets))
        for grade, choice in compute_plan(plan, offerings).items()
    }


def test_claude_subscription_takes_the_newest_version_of_each_family() -> None:
    assert grades("claude_subscription", CLAUDE) == {
        "fast": ("anthropic/claude-haiku@5.5", [("claude", "claude-haiku-5-5")]),
        "standard": ("anthropic/claude-sonnet@5.6", [("claude", "claude-sonnet-5-6")]),
        "smart": ("anthropic/claude-opus@5.6", [("claude", "claude-opus-5-6")]),
        "frontier": ("anthropic/claude-fable@5.2", [("claude", "claude-fable-5-2")]),
    }


def test_chatgpt_subscription_maps_tiers() -> None:
    result = grades("chatgpt_subscription", CODEX)
    assert {grade: key for grade, (key, _) in result.items()} == {
        "fast": "openai/gpt-luna@6",
        "standard": "openai/gpt-terra@6.1",
        "smart": "openai/gpt-sol@6.2",
        "frontier": "openai/gpt-astra@6.3",
    }


def test_limited_models_are_never_picked_and_a_missing_grade_takes_the_nearest() -> None:
    offerings = [
        offer("claude", "claude_code", "claude-sonnet-5-6"),
        offer("claude", "claude_code", "claude-opus-5-6"),
        offer("claude", "claude_code", "claude-fable-6", tier="limited"),
    ]
    result = grades("claude_subscription", offerings)
    assert result["fast"][0] == "anthropic/claude-sonnet@5.6"
    assert result["frontier"][0] == "anthropic/claude-opus@5.6"


def test_same_model_on_two_providers_is_one_grade_with_ordered_targets() -> None:
    offerings = [
        offer("router", "openrouter", "anthropic/claude-sonnet-5.6"),
        offer("claude", "claude_code", "claude-sonnet-5-6"),
    ]
    result = grades("mixed", offerings)
    assert result["standard"] == (
        "anthropic/claude-sonnet@5.6",
        [("claude", "claude-sonnet-5-6"), ("router", "anthropic/claude-sonnet-5.6")],
    )


def test_openrouter_fast_is_the_cheap_open_model() -> None:
    offerings = [
        offer("router", "openrouter", "openai/gpt-oss-120b"),
        offer("router", "openrouter", "anthropic/claude-haiku-5.5"),
        offer("router", "openrouter", "anthropic/claude-sonnet-5.6"),
        offer("router", "openrouter", "openai/text-embedding-3-small", supports_embedding=True),
    ]
    result = grades("openrouter", offerings)
    assert result["fast"] == ("openai/gpt-oss-120b", [("router", "openai/gpt-oss-120b")])
    assert result["standard"][0] == "anthropic/claude-sonnet@5.6"
    assert result["frontier"][0] == "anthropic/claude-sonnet@5.6"


def test_local_models_rank_by_size_and_skip_models_without_tools() -> None:
    offerings = [
        offer("local", "ollama", "qwen3:32b"),
        offer("local", "ollama", "qwen3:4b"),
        offer("local", "ollama", "qwen3:14b"),
        offer("local", "ollama", "llama2:70b", supports_tools=False),
    ]
    result = grades("ollama", offerings)
    assert [result[grade][1][0][1] for grade in ("fast", "standard", "smart", "frontier")] == [
        "qwen3:4b",
        "qwen3:14b",
        "qwen3:32b",
        "qwen3:32b",
    ]


def test_ranked_grades_prefer_the_newest_version_then_provider_order() -> None:
    # Two versions of one family size alike; two providers and two names serve 5.7.
    offerings = [
        offer("local", "ollama", "anthropic/claude-sonnet-5.6"),
        offer("local", "ollama", "anthropic/claude-sonnet-5.7"),
        offer("local", "ollama", "claude-sonnet-5-7"),
        offer("gpu", "ollama", "claude-sonnet-5-7"),
        offer("local", "ollama", "qwen3:32b"),
    ]
    expected = {
        "fast": (
            "anthropic/claude-sonnet@5.7",
            [("gpu", "claude-sonnet-5-7"), ("local", "anthropic/claude-sonnet-5.7")],
        ),
        "standard": ("unknown/qwen3:32b", [("local", "qwen3:32b")]),
    }
    for order in (offerings, list(reversed(offerings))):
        result = grades("ollama", order)
        assert {grade: result[grade] for grade in expected} == expected


def test_recommended_plan_follows_what_the_person_has() -> None:
    assert recommended_plan(CLAUDE) == "claude_subscription"
    assert recommended_plan(CODEX) == "chatgpt_subscription"
    assert recommended_plan([*CLAUDE, *CODEX]) == "mixed"
    assert recommended_plan([]) is None
    assert "openrouter" not in available_plans(CLAUDE)


def test_update_needs_the_new_version_on_every_provider() -> None:
    current = identify("claude-sonnet-5-6")
    offerings = [
        offer("a", "claude_code", "claude-sonnet-5-7"),
        offer("b", "openrouter", "anthropic/claude-sonnet-5.6"),
    ]
    assert newest_on_all(current, ["a", "b"], offerings) is None
    offerings.append(offer("b", "openrouter", "anthropic/claude-sonnet-5.7"))
    assert newest_on_all(current, ["a", "b"], offerings) == identify("claude-sonnet-5-7")


def test_media_preference_follows_the_catalog() -> None:
    offerings = [
        offer("oa", "openai", "dall-e-3"),
        offer("oa", "openai", "gpt-image-2"),
    ]
    choice = preferred("image_generation", offerings)
    assert choice is not None and choice.model_id == "gpt-image-2"


@pytest.mark.asyncio
async def test_bundled_catalogs_are_read_in_a_thread_before_use(monkeypatch) -> None:
    from cognis.core import model_discovery
    from cognis.core.model_setup import ModelSetup
    from cognis.providers.llm import codex, model_plans

    model_plans.catalog.cache_clear()
    model_discovery.bundled_catalog_digest.cache_clear()
    monkeypatch.setattr(codex, "_CODEX_CATALOG", None)
    readers: list[str] = []
    read_text, read_bytes = Path.read_text, Path.read_bytes

    def text(self: Path, *args: Any, **kwargs: Any) -> str:
        readers.append(threading.current_thread().name)
        return read_text(self, *args, **kwargs)

    def data(self: Path) -> bytes:
        readers.append(threading.current_thread().name)
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_text", text)
    monkeypatch.setattr(Path, "read_bytes", data)
    await ModelSetup.preload()
    loop_thread = threading.current_thread().name
    assert readers and loop_thread not in readers
    readers.clear()
    # Later use on the event loop reads nothing.
    assert model_plans.catalog()["plans"]
    assert model_discovery.bundled_catalog_digest()
    assert codex.bundled_codex_model_entries()
    assert readers == []
