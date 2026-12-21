"""Printable question wording and answers, without scoring or reader state."""

from __future__ import annotations

from typing import Any


def quiz_lines(question: dict[str, Any], language: str | None) -> list[str]:
    """Keep authored option order and explain the response expected on paper."""
    cs = language == "cs"
    instruction = {
        "single": "Vyber jednu možnost." if cs else "Choose one.",
        "multiple": "Vyber všechny správné možnosti." if cs else "Select all that apply.",
        "ordering": "Seřaď možnosti." if cs else "Put in order.",
        "numeric": "Napiš číslo." if cs else "Enter a number.",
        "short": "Krátká odpověď." if cs else "Short answer.",
    }
    return [
        f"{question['prompt']} ({instruction[question['kind']]})",
        *(f"{chr(65 + i)}) {o['label']}" for i, o in enumerate(question.get("options", []))),
    ]


def quiz_answer(question: dict[str, Any], language: str | None) -> str:
    """Print labels instead of internal IDs."""
    solution = question["solution"]
    answer = solution["answer"]
    labels = {item["id"]: item["label"] for item in question.get("options", [])}
    if question["kind"] == "numeric":
        text = f"{answer} ± {solution['tolerance']}"
        if language == "cs":
            text = text.replace(".", ",")
    elif question["kind"] == "short":
        text = " / ".join(answer)
    elif question["kind"] == "single":
        text = labels[answer]
    else:
        separator = " → " if question["kind"] == "ordering" else ", "
        text = separator.join(labels[key] for key in answer)
    return f"{text} — {solution['explanation']}"
