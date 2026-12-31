"""Provider presets whose models run inside an agent harness on an executor."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cognis.providers.llm.anthropic_subscription import bundled_anthropic_model_entries
from cognis.providers.llm.codex import bundled_codex_model_entries
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.reasoning import build_reasoning_profile, enrich_model_entry

# The preset whose catalog describes the models: Claude Code serves the models of the
# Anthropic API, Codex those of the Codex catalog, estimated at OpenAI API prices.
_CATALOG_PRESETS = {
    HarnessKind.CLAUDE_CODE: "anthropic",
    HarnessKind.CODEX: "chatgpt",
}
HARNESS_CREDENTIAL_KINDS = ("api_key", "subscription_token")
# Request features Cognis builds for the native API. A harness builds its own requests.
_NATIVE_REQUEST_FEATURES = (
    "supports_defer_loading",
    "supports_tool_search",
    "supports_native_tool_search",
    "supports_pause_turn",
    "supports_openai_namespace_tools",
    "supports_openai_allowed_tools",
    "supports_openai_apply_patch",
    "supports_responses_api",
    "supports_fast_mode",
    # Rejected before dispatch, see "Requests without a Cognis session" in the spec.
    "supports_pdf_input",
    "supports_file_input",
    "supports_audio_input",
)


def harness_kind_for_preset(preset: Any) -> HarnessKind | None:
    """Return the harness a provider preset runs, or ``None`` for other presets."""

    try:
        return HarnessKind(str(preset or "").strip().lower())
    except ValueError:
        return None


def uses_chatgpt_sign_in(config: Mapping[str, Any]) -> bool:
    """Whether Codex runs with the ChatGPT sign-in that Cognis keeps and refreshes."""

    return (
        harness_kind_for_preset(config.get("preset")) is HarnessKind.CODEX
        and config.get("credential_kind") == "subscription_token"
    )


def uses_claude_code_subscription(config: Mapping[str, Any]) -> bool:
    """Whether Claude Code runs with a subscription token, signed in or from setup-token."""

    return (
        harness_kind_for_preset(config.get("preset")) is HarnessKind.CLAUDE_CODE
        and config.get("credential_kind") == "subscription_token"
    )


def with_default_harness_credential(config: dict[str, Any], provider_id: str) -> dict[str, Any]:
    """Name the stored secret of a Claude Code subscription that has none yet.

    The sign-in writes its token into the secret the provider names, so a provider created
    to sign in later needs a name before the token exists.
    """

    auth = config.get("auth_config")
    if not uses_claude_code_subscription(config) or (
        isinstance(auth, dict)
        and (auth.get("mode") != "secret" or str(auth.get("secret_name") or "").strip())
    ):
        return config
    return {
        **config,
        "auth_config": {"mode": "secret", "secret_name": f"claude_code_token_{provider_id}"},
    }


def catalog_preset(preset: str) -> str:
    """Return the preset that describes the models of ``preset``."""

    harness = harness_kind_for_preset(preset)
    return _CATALOG_PRESETS[harness] if harness is not None else preset


def harness_model_entries(harness: HarnessKind) -> list[dict[str, Any]]:
    """Return the models a harness provider can offer, without asking the account."""

    entries = (
        bundled_anthropic_model_entries()
        if harness is HarnessKind.CLAUDE_CODE
        else bundled_codex_model_entries()
    )
    return [
        harness_model_entry(
            harness, enrich_model_entry(entry, provider_preset=_CATALOG_PRESETS[harness])
        )
        for entry in entries
    ]


def harness_default_model(harness: HarnessKind) -> str:
    """Return the model a new provider starts with.

    Codex: the model its catalog puts first. Claude Code: the newest Sonnet, which every
    Claude subscription includes.
    """

    ids = [str(entry["model_id"]) for entry in harness_model_entries(harness)]
    if harness is HarnessKind.CODEX:
        return ids[0]
    prefix = "claude-sonnet-"
    return max(
        (model_id for model_id in ids if model_id.startswith(prefix)),
        key=lambda model_id: [int(part) for part in model_id.removeprefix(prefix).split("-")],
    )


def with_default_harness_models(config: dict[str, Any]) -> dict[str, Any]:
    """Give a new harness provider without models those of the catalog."""

    harness = harness_kind_for_preset(config.get("preset"))
    if harness is None or config.get("models"):
        return config
    return {
        **config,
        "models": [{"model_id": entry["model_id"]} for entry in harness_model_entries(harness)],
        "default_model": config.get("default_model") or harness_default_model(harness),
    }


def harness_model_entry(harness: HarnessKind, entry: dict[str, Any]) -> dict[str, Any]:
    """Return the metadata of a model behind its native API as the harness serves it."""

    efforts = list(entry.get("reasoning_efforts") or [])
    if harness is HarnessKind.CLAUDE_CODE:
        profile = build_reasoning_profile(
            entry["model_id"], provider_preset="anthropic", supports_reasoning=bool(efforts)
        )
        # ``claude --effort`` cannot switch thinking off, and it has no effect on models
        # that only know a thinking budget.
        accepted = {"default"}
        if profile.family == "anthropic_adaptive":
            accepted.update(profile.positive_efforts)
        efforts = [effort for effort in efforts if effort in accepted]
    return {
        **entry,
        **dict.fromkeys(_NATIVE_REQUEST_FEATURES, False),
        "fast_mode_parameter": None,
        "fast_mode_tier": None,
        "openai_apply_patch_tool_type": None,
        "reasoning_efforts": efforts,
        "supported_cache_ttls": [],
        "supports_structured_output": True,
        "context_owner": "harness",
    }
