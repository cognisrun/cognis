from __future__ import annotations

import pytest

from cognis.runtime_settings import HOT_APPLIED_SETTING_KEYS
from cognis.settings_schema import (
    DEFAULT_SETTINGS,
    SETTINGS_REGISTRY,
    exposed_setting_keys,
    known_setting_keys,
    validate_setting_value,
)


@pytest.mark.parametrize(
    "key,value",
    [
        ("session.memory_instructions_max_tokens", 2000),
        ("session.core_memories_max_tokens", 2000),
        ("session.immutable_prefix_repair_cooldown_seconds", 300),
        ("session.recall_ttl_seconds", 86400),
        ("session.optional_recall_timeout_seconds", 5.0),
    ],
)
def test_ws6_session_settings_are_known_and_validated(key: str, value: int | float) -> None:
    assert key in known_setting_keys()
    validate_setting_value(key, value)


@pytest.mark.parametrize(
    "key",
    [
        "session.memory_instructions_max_tokens",
        "session.core_memories_max_tokens",
        "session.recall_ttl_seconds",
        "session.optional_recall_timeout_seconds",
    ],
)
def test_ws6_positive_session_settings_reject_zero(key: str) -> None:
    with pytest.raises(ValueError, match="greater than zero|at least 0.1"):
        validate_setting_value(key, 0)


def test_immutable_prefix_repair_cooldown_allows_zero() -> None:
    validate_setting_value("session.immutable_prefix_repair_cooldown_seconds", 0)


def test_usage_analytics_defaults_on_and_requires_restart() -> None:
    usage = SETTINGS_REGISTRY["usage.enabled"]
    assert usage.default is True
    assert usage.value_type == "boolean"
    assert usage.application_scope == "next_runtime"
    assert usage.label == "Usage analytics"
    assert usage.key in exposed_setting_keys()
    validate_setting_value(usage.key, False)
    with pytest.raises(ValueError):
        validate_setting_value(usage.key, "false")


def test_new_runtime_defaults_are_registered() -> None:
    assert DEFAULT_SETTINGS["session.step_timeout_seconds"] == ("session", 14400)
    assert DEFAULT_SETTINGS["session.max_tool_calls_per_turn"] == ("session", 500)
    assert DEFAULT_SETTINGS["session.max_llm_cycles_per_turn"] == ("session", 150)


def test_every_exposed_setting_has_metadata_and_runtime_semantics() -> None:
    exposed = exposed_setting_keys()
    assert exposed
    for key in exposed:
        spec = SETTINGS_REGISTRY[key]
        assert spec.label
        assert spec.description
        assert spec.category
        assert spec.section
        assert spec.value_type
        assert spec.application_scope in {"hot", "next_operation", "next_runtime"}
        assert not spec.deprecated

    registered_hot = {
        key
        for key, spec in SETTINGS_REGISTRY.items()
        if spec.exposed and spec.application_scope == "hot"
    }
    assert registered_hot == set(HOT_APPLIED_SETTING_KEYS)


def test_zero_disables_managed_conversation_cleanup() -> None:
    validate_setting_value("managed_conversations.cleanup_retention_days", 0)


def test_executor_policy_changes_apply_to_next_runtime_without_cleanup() -> None:
    for key in (
        "executors.allow_in_process",
        "executors.allow_subprocess",
        "work.source_preview_max_lifetime_seconds",
    ):
        spec = SETTINGS_REGISTRY[key]
        assert spec.application_scope == "next_runtime"
        assert key not in HOT_APPLIED_SETTING_KEYS


def test_hidden_settings_are_preserved_but_explicitly_deprecated() -> None:
    hidden = {key for key, spec in SETTINGS_REGISTRY.items() if not spec.exposed}
    assert hidden
    assert hidden <= known_setting_keys()
    assert all(SETTINGS_REGISTRY[key].deprecated for key in hidden)


@pytest.mark.parametrize(
    ("key", "default", "accepted", "rejected"),
    [
        (
            "web.browser_search.engines",
            ["google", "duckduckgo", "brave", "startpage"],
            [["startpage", "google"]],
            [[], ["bing"], ["google", "google"], "google"],
        ),
        ("web.browser_search.parallel", 2, [1, 4], [0, 5, 2.5, True]),
        ("web.browser_search.max_sessions_per_user", 4, [1, 8], [0, 9]),
        ("web.browser_search.session_idle_seconds", 900, [60, 3600], [59, 3601]),
        ("web.browser_search.min_interval_seconds", 3, [1, 60], [0, 61]),
        ("web.browser_search.captcha_cooldown_seconds", 1800, [60, 86400], [59, 86401]),
        ("web.browser.human_timing", "normal", ["off", "low", "high"], ["fast", ""]),
        ("web.search_browser_budget_seconds", 75, [10, 300], [9, 301]),
        ("web.fetch_primary_budget_ratio", 0.4, [0.1, 0.9, 0.5], [0.05, 0.95, "0.4"]),
    ],
)
def test_web_browser_knobs_have_reliability_first_defaults_and_ranges(
    key: str, default: object, accepted: list[object], rejected: list[object]
) -> None:
    assert DEFAULT_SETTINGS[key] == ("web", default)
    assert SETTINGS_REGISTRY[key].application_scope == "next_runtime"
    validate_setting_value(key, default)
    for value in accepted:
        validate_setting_value(key, value)
    for value in rejected:
        with pytest.raises(ValueError):
            validate_setting_value(key, value)


def test_single_sign_on_account_settings_default_to_administrator_created_accounts() -> None:
    provision = SETTINGS_REGISTRY["security.sso_auto_provision"]
    domains = SETTINGS_REGISTRY["security.sso_auto_provision_domains"]

    assert (provision.default, provision.value_type) == (False, "boolean")
    assert (domains.default, domains.value_type) == ([], "string_list")
    for spec in (provision, domains):
        assert spec.application_scope == "next_operation"
        assert spec.key in exposed_setting_keys()
    validate_setting_value(provision.key, True)
    validate_setting_value(domains.key, [])
    validate_setting_value(domains.key, ["example.com", "sub.example.org"])


@pytest.mark.parametrize(
    "value",
    [
        "example.com",
        [1],
        ["@example.com"],
        ["ada@example.com"],
        ["example .com"],
        [""],
        [".example.com"],
        ["example.com."],
        ["example..com"],
        ["example.com", "EXAMPLE.com"],
        ["a" * 254],
        [f"d{index}.example.com" for index in range(201)],
    ],
)
def test_single_sign_on_account_domains_must_be_plain_email_domains(value: object) -> None:
    with pytest.raises(ValueError, match="security.sso_auto_provision_domains"):
        validate_setting_value("security.sso_auto_provision_domains", value)
