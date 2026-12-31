"""Which enabled idle hooks of an agent run together, and the one definition they share.

An agent's enabled idle fork prompts run as one detached execution with one fork of
the chat, unless an assignment asks to run separately. The combined run has its own
stable hook ID, so its previous-outcome handoff, work coverage and fork slot belong to
the combination, not to one of its parts. One hook runs at most once per idle
occurrence: a hook already covered by a run of that occurrence (its own, or as a part
of the combined run) is not grouped again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import Field

from cognis.models.hooks import HookDefinition

COMBINED_HOOK_ID = "system:idle-hooks"
MAX_TIMEOUT_SECONDS = 3600
# The combined prompt in its hook envelope, as a JSON string (ASCII-escaped, as Intaris
# counts it). It is the most one valid hook can reach: a rendered prompt is at most
# 32,000 UTF-8 bytes and escaping grows a byte at most sixfold (a control character
# becomes \u00XX). A combined pass therefore never carries more next to its
# previous-outcome handoff than a single hook could. Parts beyond it run alone later.
# Plus the envelope, the pass's intro and a section heading, with a 120-character name.
COMBINED_PROMPT_BUDGET = 6 * 32_000 + 3_000
# The joined templates, stored only as the run's configuration in the Cognis database:
# room for about thirty templates of the largest size.
COMBINED_TEMPLATE_MAX_CHARS = 1_000_000


class CombinedHookDefinition(HookDefinition):
    """The pinned definition of a combined run: room for several parts' whole prompts.

    Each part is a valid hook of its own; joining them must not fail on the size
    limit one authored hook has. ``COMBINED_PROMPT_BUDGET`` bounds what is dispatched.
    """

    prompt: str = Field(default="", max_length=COMBINED_TEMPLATE_MAX_CHARS)


def pinned_definition(hook_id: str, data: dict[str, Any]) -> HookDefinition:
    """Validate the definition a run pinned, combined or not."""
    if hook_id == COMBINED_HOOK_ID:
        return CombinedHookDefinition.model_validate(data)
    return HookDefinition.model_validate(data)


@dataclass(frozen=True)
class HookPart:
    """One enabled assignment with its resolved definition."""

    hook_id: str
    definition: HookDefinition
    revision: int
    assignment: Any


def combinable(definition: HookDefinition) -> bool:
    """Idle fork prompts share the chat's history and can run in one pass."""
    return (
        definition.trigger == "conversation_idle"
        and definition.action == "prompt"
        and definition.mode == "fork"
    )


def group_idle(parts: list[HookPart], covered: set[str]) -> list[tuple[str, list[HookPart]]]:
    """Return ``(unit hook ID, parts)`` for the idle parts not yet covered.

    ``parts`` are the agent's enabled idle assignments eligible for one occurrence;
    ``covered`` holds every hook ID a run of that occurrence already executed,
    including the combined ID and its parts. Two or more combinable parts form the
    combined unit. When the combined run of the occurrence already exists, later
    parts run alone rather than creating a second combination.
    """
    pending = sorted(
        (part for part in parts if part.hook_id not in covered), key=lambda part: part.hook_id
    )
    together = [
        part
        for part in pending
        if combinable(part.definition) and not part.assignment.run_separately
    ]
    if COMBINED_HOOK_ID in covered or len(together) < 2:
        together = []
    joined = {part.hook_id for part in together}
    units: list[tuple[str, list[HookPart]]] = [
        (part.hook_id, [part]) for part in pending if part.hook_id not in joined
    ]
    if together:
        units.append((COMBINED_HOOK_ID, together))
    return units


def unit_idle_seconds(parts: list[HookPart]) -> int:
    """A combination starts when its slowest part would start."""
    return max(part.definition.idle_seconds for part in parts)


def compose(parts: list[HookPart], prompts: list[str], idle_seconds: int) -> CombinedHookDefinition:
    """The pinned definition of one combined run from its included parts' rendered prompts.

    Conditions were evaluated per part before this; the combination has none.
    """
    names = [part.definition.name for part in parts]
    name = ", ".join(names)
    if len(name) > 120:
        name = name[:119] + "…"
    description = " ".join(
        f"{part.definition.name}: {part.definition.description}".strip() for part in parts
    )[:2000]
    sections = "\n\n".join(
        f"## {part.definition.name}\n\n{prompt.strip()}"
        for part, prompt in zip(parts, prompts, strict=True)
    )
    prompt = (
        "Several hooks run together in this one pass. Do each part below on its own "
        "terms: finishing one part does not finish the others, and a part with nothing "
        "worth doing is skipped. Finish with one short report that has a line per part.\n\n"
        + sections
    )
    return CombinedHookDefinition(
        name=name,
        description=description,
        trigger="conversation_idle",
        idle_seconds=idle_seconds,
        action="prompt",
        mode="fork",
        prompt=prompt,
        timeout_seconds=min(
            MAX_TIMEOUT_SECONDS, sum(part.definition.timeout_seconds for part in parts)
        ),
    )


def run_parts(run: Any) -> list[str]:
    """Hook IDs a run executes: its own, or the included parts of a combined run."""
    if run.hook_id != COMBINED_HOOK_ID:
        return [run.hook_id]
    return [
        part["hook_id"]
        for part in (run.configuration or {}).get("_parts", [])
        if part.get("included")
    ]


def run_coverage(run: Any) -> set[str]:
    """Hook IDs a run of an occurrence covers, whether or not their condition held."""
    return {run.hook_id} | {part["hook_id"] for part in (run.configuration or {}).get("_parts", [])}
