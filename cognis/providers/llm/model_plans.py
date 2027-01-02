"""Plans that fill the model grades from the models providers offer (pure, no I/O)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal

from cognis.providers.llm.hosted import is_chat_model
from cognis.providers.llm.model_identity import ModelIdentity, identify

Grade = Literal["fast", "standard", "smart", "frontier"]
GRADES: tuple[Grade, ...] = ("fast", "standard", "smart", "frontier")
# The grade each role uses when Cognis chooses its model, with the role's effort.
GRADE_ROLES: dict[str, tuple[Grade, str | None]] = {
    "default": ("smart", "low"),
    "classifier": ("fast", None),
    "auxiliary_generation": ("fast", None),
    "audio_narrative": ("fast", None),
    "evaluator": ("standard", None),
}
_CATALOG = Path(__file__).parent / "data" / "model_families.json"
_SIZE = re.compile(r"(\d+(?:\.\d+)?)b\b")


@cache
def catalog() -> Mapping[str, Any]:
    """The bundled family catalog."""
    data: Mapping[str, Any] = json.loads(_CATALOG.read_text(encoding="utf-8"))
    return data


def plan_ids() -> tuple[str, ...]:
    """Every plan the catalog defines, in display order."""
    return tuple(catalog()["plans"])


@dataclass(frozen=True)
class Offering:
    """One model a provider offers, as saved in the provider's model list."""

    provider_id: str
    preset: str | None
    model_id: str
    entry: Mapping[str, Any]

    @property
    def identity(self) -> ModelIdentity:
        """The model's provider-independent identity."""
        return identify(self.model_id)

    @property
    def subscription(self) -> bool:
        """Served through a subscription, which comes first among equal providers."""
        return self.preset in catalog()["subscription_presets"]

    def serves_agents(self) -> bool:
        """A text model with tools that a plan may pick on its own."""
        return (
            is_chat_model(dict(self.entry))
            and self.entry.get("supports_tools", True) is not False
            and self.entry.get("tier") != "limited"
        )


@dataclass(frozen=True)
class GradeChoice:
    """One exact model identity and the providers that serve it, in failover order."""

    identity: ModelIdentity
    targets: tuple[tuple[str, str], ...]


def ordered(offerings: Iterable[Offering]) -> list[Offering]:
    """Provider order: subscriptions first, then by provider ID, then by model ID.

    A total order, so every replica builds the same targets from the same offerings.
    """
    return sorted(
        offerings, key=lambda item: (not item.subscription, item.provider_id, item.model_id)
    )


def choice_for(identity: ModelIdentity, offerings: Iterable[Offering]) -> GradeChoice | None:
    """Every provider that offers exactly ``identity``."""
    matches = ordered(item for item in offerings if item.identity == identity)
    seen: set[str] = set()
    targets = []
    for item in matches:
        if item.provider_id not in seen:
            seen.add(item.provider_id)
            targets.append((item.provider_id, item.model_id))
    return GradeChoice(identity, tuple(targets)) if targets else None


def newest_in_family(family_key: str, offerings: Iterable[Offering]) -> ModelIdentity | None:
    """The newest version of a family that any of ``offerings`` has."""
    versions = [item.identity for item in offerings if item.identity.family_key == family_key]
    return max(versions, key=lambda identity: identity.version) if versions else None


def newest_on_all(
    current: ModelIdentity, providers: Sequence[str], offerings: Iterable[Offering]
) -> ModelIdentity | None:
    """The newest version of ``current``'s family newer than it that every provider offers."""
    available: dict[ModelIdentity, set[str]] = {}
    for item in offerings:
        identity = item.identity
        if identity.family_key == current.family_key and identity.version > current.version:
            available.setdefault(identity, set()).add(item.provider_id)
    complete = [identity for identity, has in available.items() if set(providers) <= has]
    return max(complete, key=lambda identity: identity.version) if complete else None


def _size(model_id: str) -> float:
    match = _SIZE.search(model_id.lower())
    return float(match[1]) if match else 0.0


def _ranked(offerings: Sequence[Offering]) -> dict[Grade, GradeChoice]:
    """Grades by size for models without a catalog family (local models).

    Each family takes part with its newest version only; families are ranked by size,
    then by family key. A total order: the result depends on the offerings, not on
    their order or on hashing, so every replica chooses the same.
    """
    newest: dict[str, ModelIdentity] = {}
    for item in offerings:
        known = newest.get(item.identity.family_key)
        if known is None or item.identity.version > known.version:
            newest[item.identity.family_key] = item.identity
    identities = sorted(
        newest.values(),
        key=lambda identity: (_size(identity.family), identity.family_key),
    )
    if not identities:
        return {}
    picks = {
        "fast": identities[0],
        "standard": identities[len(identities) // 2],
        "smart": identities[-1],
        "frontier": identities[-1],
    }
    result: dict[Grade, GradeChoice] = {}
    for grade, identity in picks.items():
        choice = choice_for(identity, offerings)
        if choice is not None:
            result[grade] = choice  # type: ignore[index]
    return result


def fill_missing(choices: Mapping[Grade, GradeChoice]) -> dict[Grade, GradeChoice]:
    """Give an empty grade the nearest filled one, looking towards ``fast`` first."""
    result: dict[Grade, GradeChoice] = {}
    for index, grade in enumerate(GRADES):
        order = [*reversed(GRADES[:index]), *GRADES[index + 1 :]]
        for candidate in (grade, *order):
            if candidate in choices:
                result[grade] = choices[candidate]
                break
    return result


def plan_offerings(plan_id: str, offerings: Iterable[Offering]) -> list[Offering]:
    """The offerings a plan may use: its presets' text models with tools."""
    presets = catalog()["plans"][plan_id]["presets"]
    return [
        item
        for item in offerings
        if item.serves_agents() and (not presets or item.preset in presets)
    ]


def compute_plan(plan_id: str, offerings: Iterable[Offering]) -> dict[Grade, GradeChoice]:
    """Fill every grade the plan can from ``offerings``; empty when it can fill none."""
    plan = catalog()["plans"][plan_id]
    usable = plan_offerings(plan_id, offerings)
    choices: dict[Grade, GradeChoice] = {}
    for grade, families in plan["grades"].items():
        for family in families:
            identity = newest_in_family(family, usable)
            if identity is not None and (choice := choice_for(identity, usable)):
                choices[grade] = choice
                break
    if not choices:
        choices = _ranked(usable)
    return fill_missing(choices)


def available_plans(offerings: Sequence[Offering]) -> list[str]:
    """Plans that can fill at least one grade."""
    return [plan_id for plan_id in plan_ids() if compute_plan(plan_id, offerings)]


def recommended_plan(offerings: Sequence[Offering]) -> str | None:
    """The single-provider plan when one fits, else ``mixed`` when anything fits."""
    available = available_plans(offerings)
    specific = [plan_id for plan_id in available if plan_id != "mixed"]
    if len(specific) == 1:
        return specific[0]
    return "mixed" if "mixed" in available else None


def retirement_successor(identity: ModelIdentity) -> str | None:
    """The catalog's explicit successor of a retired model, or ``None`` if not retired."""
    retired: Mapping[str, str | None] = catalog()["retired"]
    return retired.get(identity.key) if identity.key in retired else None


def retirement_successor_on_all(
    identity: ModelIdentity, providers: Sequence[str], offerings: Iterable[Offering]
) -> ModelIdentity | None:
    """One version that replaces a retired ``identity`` on every one of ``providers``.

    The newest newer version of the family they all offer, else the catalog's
    explicit successor when they all offer it.
    """
    offerings = list(offerings)
    newer = newest_on_all(identity, providers, offerings)
    if newer is not None:
        return newer
    explicit = retirement_successor(identity)
    if explicit is None:
        return None
    has = {item.provider_id for item in offerings if item.identity.key == explicit}
    if not set(providers) <= has:
        return None
    return next(item.identity for item in offerings if item.identity.key == explicit)


def is_retired_in_catalog(identity: ModelIdentity) -> bool:
    """Whether the catalog lists the identity as retired."""
    return identity.key in catalog()["retired"]


def media_preferences(role: str) -> tuple[re.Pattern[str], ...]:
    """Ordered patterns of preferred models for a media role."""
    return tuple(re.compile(pattern) for pattern in catalog()["media"].get(role, ()))


def preferred(role: str, offerings: Sequence[Offering]) -> Offering | None:
    """The best of ``offerings`` for a media role: catalog preference, then order."""
    candidates = ordered(offerings)
    for pattern in media_preferences(role):
        for item in candidates:
            if pattern.search(item.model_id.lower()):
                return item
    return candidates[0] if candidates else None
