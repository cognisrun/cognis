"""Typed Intaris evaluation mode and staged-rollout default."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast, get_args

IntarisEvaluation = Literal["legacy", "strict", "balanced", "bounded_autonomy", "rules"]
DEFAULT_INTARIS_EVALUATION: IntarisEvaluation = "balanced"

# How much the deterministic ``rules`` evaluation allows without asking; other
# evaluation modes ignore it.
GuardrailsPreset = Literal["cautious", "balanced", "autonomous"]
DEFAULT_GUARDRAILS_PRESET: GuardrailsPreset = "balanced"

JudgeMode = Literal["off", "advisory", "auto"]
# Intaris applies this to a rules session whose policy names no Judge mode.
INTARIS_DEFAULT_JUDGE_MODE: JudgeMode = "auto"


@dataclass(frozen=True)
class EffectiveEvaluation:
    """The evaluation an Intaris session acknowledged, with its Rules settings."""

    evaluation: IntarisEvaluation
    preset: GuardrailsPreset | None = None
    judge_mode: JudgeMode | None = None


def acknowledged_evaluation(policy: Mapping[str, Any] | None) -> EffectiveEvaluation | None:
    """Read the effective evaluation from a policy Intaris acknowledged.

    The one validator for session creation inputs, inherited delegation and the
    policy snapshot. ``None`` means the policy names nothing Cognis supports, or
    there is no policy at all. A policy without a version is legacy (the
    deployed legacy schema omits it).
    """
    if policy is None:
        return None
    version = policy.get("evaluation_policy_version", "legacy")
    if version == "legacy":
        return EffectiveEvaluation("legacy")
    profile = policy.get("profile")
    if version != "hybrid_v1" or profile == "legacy" or profile not in get_args(IntarisEvaluation):
        return None
    if profile != "rules":
        return EffectiveEvaluation(cast(IntarisEvaluation, profile))
    preset = policy.get("preset")
    judge = policy.get("judge")
    mode = (judge if isinstance(judge, Mapping) else {}).get("mode", INTARIS_DEFAULT_JUDGE_MODE)
    if preset not in get_args(GuardrailsPreset) or mode not in get_args(JudgeMode):
        return None
    return EffectiveEvaluation("rules", cast(GuardrailsPreset, preset), cast(JudgeMode, mode))
