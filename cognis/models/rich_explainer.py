"""Composition of a short lesson from existing Rich primitives."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

LEVELS = ("preschool", "elementary", "lower_secondary", "high_school", "university", "expert")
DESCRIPTOR: dict[str, Any] = {
    "schema_version": "cognis.rich.explainer.v1",
    "presentation": "explainer",
    "summary": (
        "64 KiB. Require title, language (cs/en), audience and six ordered blocks: "
        "markdown intuition (400 chars), model with description and change_description "
        "(600 each), optional companion chart, steps.items (2–6 title/content pairs), markdown role example or analogy "
        "(1600 chars), quiz, section.blocks [markdown next topics, source_list]. "
        "Supply 1–5 titled HTTPS sources at root. Math from high_school only."
    ),
    "audience": list(LEVELS),
}


def validate_explainer(payload: dict[str, Any]) -> None:
    """Validate visible lesson slots, independently of authoring entry point."""
    from cognis.models.deliverable import RICH_LANGUAGES, RichPayloadValidationError
    from cognis.rendering.rich_math import has_math

    def require(ok: object, path: str, expected: str, reason: str = "invalid_explainer") -> None:
        if not ok:
            raise RichPayloadValidationError(reason=reason, path=path, expected=expected)

    def text(obj: Any, key: str, path: str, limit: int) -> None:
        value = obj.get(key) if isinstance(obj, dict) else None
        require(
            isinstance(value, str) and 0 < len(value.strip()) <= limit,
            f"{path}.{key}",
            f"Nonblank text up to {limit} characters",
        )

    level = payload.get("audience")
    require(level in LEVELS, "$.audience", ", ".join(LEVELS))
    require(payload.get("language") in RICH_LANGUAGES, "$.language", "cs or en")
    text(payload, "title", "$", 160)
    blocks = payload.get("blocks", [])
    kinds = ["markdown", "model", "steps", "markdown", "quiz", "section"]
    if len(blocks) == 7:
        kinds.insert(2, "chart")
    require(len(blocks) == len(kinds), "$.blocks", DESCRIPTOR["summary"])
    for i, kind in enumerate(kinds):
        require(blocks[i].get("type") == kind, f"$.blocks[{i}].type", kind)
    opening, model, *_, steps, example, _, end = blocks
    step_path = f"$.blocks[{len(blocks) - 4}].items"
    example_path = f"$.blocks[{len(blocks) - 3}]"
    next_path = f"$.blocks[{len(blocks) - 1}].blocks"
    text(opening, "content", "$.blocks[0]", 400)
    text(model, "description", "$.blocks[1]", 600)
    text(model, "change_description", "$.blocks[1]", 600)
    items = steps.get("items")
    require(isinstance(items, list) and 2 <= len(items) <= 6, step_path, "2–6 steps")
    for i, item in enumerate(steps["items"]):
        text(item, "title", f"{step_path}[{i}]", 100)
        text(item, "content", f"{step_path}[{i}]", 800)
    require(
        example.get("role") in ("example", "analogy"), f"{example_path}.role", "example or analogy"
    )
    text(example, "content", example_path, 1600)
    children = end.get("blocks", [])
    require(
        isinstance(children, list)
        and [b.get("type") for b in children] == ["markdown", "source_list"],
        next_path,
        "Next topics in markdown followed by source_list",
    )
    text(children[0], "content", f"{next_path}[0]", 600)
    require(
        1 <= len(children[0]["content"].strip().splitlines()) <= 3,
        f"{next_path}[0].content",
        "1–3 topics, one per line",
    )
    sources = payload.get("sources", [])
    require(1 <= len(sources) <= 5, "$.sources", "1–5 titled HTTPS sources")
    for i, source in enumerate(sources):
        text(source, "title", f"$.sources[{i}]", 240)
        text(source, "url", f"$.sources[{i}]", 2048)
        try:
            url = urlsplit(source["url"])
            valid = url.scheme == "https" and url.hostname and not url.username
        except ValueError:
            valid = False
        require(valid, f"$.sources[{i}].url", "HTTPS source link")

    def inspect(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "math" and child:
                    require(False, path + ".math", "Use words or counts", "math_not_allowed")
                inspect(child, f"{path}.{key[:64]}")
        elif isinstance(value, list):
            for i, child in enumerate(value):
                inspect(child, f"{path}[{i}]")
        elif isinstance(value, str):
            # The shared scanner also counts invalid candidates; amounts such as "$5" stay text.
            require(
                not has_math(value),
                path,
                "Use words or counts",
                "math_not_allowed",
            )

    if level in LEVELS[:3]:
        inspect(payload, "$")
