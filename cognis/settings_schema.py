"""Typed registry and validation for DB-backed application settings."""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from cognis.core.federation.identity import InvalidIdentityError, canonicalize_origin

SettingValueType = Literal["boolean", "integer", "number", "string", "string_list"]
SettingApplicationScope = Literal["hot", "next_operation", "next_runtime", "hidden"]


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """Authoritative metadata and runtime contract for one persisted setting."""

    key: str
    label: str
    description: str
    category: str
    section: str
    default: object
    value_type: SettingValueType
    application_scope: SettingApplicationScope
    exposed: bool = True
    options: tuple[object, ...] = ()
    minimum: int | float | None = None
    maximum: int | float | None = None
    unit: str | None = None
    deprecated: bool = False


WEB_SEARCH_BACKEND_NAMES: Final = ("browser", "searxng", "brave", "tavily", "direct")
WEB_FETCH_BACKEND_NAMES: Final = ("direct", "browser", "tavily")
DEFAULT_WEB_SEARCH_BACKENDS: Final = ("browser", "searxng", "brave", "tavily", "direct")
DEFAULT_WEB_FETCH_BACKENDS: Final = ("direct", "browser")
WEB_BROWSER_SEARCH_ENGINES: Final = ("google", "duckduckgo", "brave", "startpage")
WEB_HUMAN_TIMING_INTENSITIES: Final = ("off", "low", "normal", "high")

_DEFAULT_VALUES: Final[dict[str, tuple[str, object]]] = {
    "usage.enabled": ("usage", True),
    "usage.retention_enabled": ("usage", False),
    "usage.detail_retention_days": ("usage", 30),
    "usage.quota_history_retention_days": ("usage", 365),
    "usage.bookkeeping_retention_days": ("usage", 30),
    "session.compaction_preserve_turns": ("session", 10),
    "session.compaction_max_input_tokens": ("session", 0),
    "session.compaction_llm_max_attempts": ("session", 2),
    "session.compaction_max_recursion": ("session", 2),
    "session.compaction_fallback_enabled": ("session", True),
    "session.step_timeout_seconds": ("session", 14400),
    "session.stale_after_seconds": ("session", 300),
    "session.llm_stream_idle_timeout_seconds": ("session", 300),
    "session.llm_stream_max_retries": ("session", 3),
    "session.route_failback_idle_seconds": ("session", 3600),
    "session.memory_instructions_max_tokens": ("session", 2000),
    "session.core_memories_max_tokens": ("session", 2000),
    "session.immutable_prefix_repair_cooldown_seconds": ("session", 300),
    "session.recall_ttl_seconds": ("session", 86400),
    "session.optional_recall_timeout_seconds": ("session", 0.5),
    "session.max_tool_calls_per_turn": ("session", 500),
    "session.max_llm_cycles_per_turn": ("session", 150),
    "session.idle_timeout_seconds": ("session", 1800),
    "session.long_lived_chat_idle_compaction_seconds": ("session", 21600),
    "session.long_lived_chat_idle_compaction_min_events": ("session", 20),
    "session.max_session_age_seconds": ("session", 86400),
    "session.max_delegation_depth": ("session", 5),
    "session.max_active_turns_per_user": ("session", 20),
    "session.max_queued_messages": ("session", 20),
    "session.escalation_timeout_seconds": ("session", 300),
    "session.step_request_questions_timeout_seconds": ("session", 3600),
    "session.cache_max_entries": ("session", 200),
    "session.prior_thinking_projection_enabled": ("session", True),
    "session.follow_up_context_replay_enabled": ("session", True),
    "work.source_preview_max_lifetime_seconds": ("work", 0),
    "managed_conversations.cleanup_retention_days": ("managed_conversations", 7),
    "goal.default_max_turns": ("goal", 5),
    "loop.default_expiry_days": ("loop", 7),
    "loop.max_expiry_days": ("loop", 30),
    "search.display_min_score": ("search", 0.2),
    "evaluator.timeout_ms": ("evaluator", 180000),
    "decision_engine.inline_max_length": ("decision_engine", 200),
    "security.non_bypassable_tools": (
        "security",
        ["shell", "bash", "write_file", "delete_file"],
    ),
    "security.api_read_requests_per_minute": ("security", 600),
    "security.api_write_requests_per_minute": ("security", 200),
    "security.token_ttl_seconds": ("security", 3600),
    "security.max_connections": ("security", 100),
    "security.ws_auth_timeout_seconds": ("security", 10),
    "security.mfa_policy": ("security", "optional"),
    "security.sso_auto_provision_domains": ("security", []),
    "mcp.tool_timeout_seconds": ("mcp", 300),
    "mcp.connect_timeout_seconds": ("mcp", 15),
    "web.backend": ("web", "direct"),
    "web.search_backend": ("web", "direct"),
    "web.fetch_backend": ("web", "direct"),
    "web.search_backends": ("web", list(DEFAULT_WEB_SEARCH_BACKENDS)),
    "web.fetch_backends": ("web", list(DEFAULT_WEB_FETCH_BACKENDS)),
    "web.browser_search_enabled": ("web", True),
    "web.browser_search.engines": ("web", list(WEB_BROWSER_SEARCH_ENGINES)),
    "web.browser_search.parallel": ("web", 2),
    "web.browser_search.max_sessions_per_user": ("web", 4),
    "web.browser_search.session_idle_seconds": ("web", 900),
    "web.browser_search.min_interval_seconds": ("web", 3),
    "web.browser_search.captcha_cooldown_seconds": ("web", 1800),
    "web.browser.human_timing": ("web", "normal"),
    "web.search_browser_budget_seconds": ("web", 75),
    "web.fetch_primary_budget_ratio": ("web", 0.4),
    "web.fetch_fallback_browser": ("web", True),
    "web.captcha_solving_enabled": ("web", True),
    "web.tavily_enabled": ("web", True),
    "web.brave_enabled": ("web", True),
    "web.searxng_enabled": ("web", True),
    "web.searxng_url": ("web", ""),
    "web.searxng_engines": ("web", ""),
    "web.searxng_categories": ("web", ""),
    "web.searxng_language": ("web", ""),
    "web.browser_fetch.session_idle_seconds": ("web", 60),
    "web.browser_fetch.wait_timeout_seconds": ("web", 30),
    "web.browser_fetch.navigation_timeout_seconds": ("web", 60),
    "web.browser_fetch.wait_until": ("web", "domcontentloaded"),
    "web.browser_fetch.network_idle_after_dom_seconds": ("web", 3),
    "web.browser_fetch.headed_fallback_enabled": ("web", True),
    "web.concurrency.global_cap": ("web", 32),
    "web.concurrency.per_host_cap": ("web", 4),
    "web.concurrency.direct_cap": ("web", 16),
    "web.concurrency.direct_search_cap": ("web", 2),
    "web.concurrency.tavily_cap": ("web", 8),
    "web.concurrency.brave_cap": ("web", 2),
    "web.concurrency.searxng_cap": ("web", 4),
    "web.concurrency.browser_cap": ("web", 4),
    "web.rate_limit.tavily_qps": ("web", 5.0),
    "web.rate_limit.direct_search_qps": ("web", 1.0),
    "web.rate_limit.brave_qps": ("web", 1.0),
    "web.rate_limit.searxng_qps": ("web", 5.0),
    "executors.allow_in_process": ("executors", True),
    "executors.allow_subprocess": ("executors", True),
    "executors.secondary_assignment_ttl_seconds": ("executors", 3600),
    "executors.secondary_disconnect_retry_seconds": ("executors", 15),
    "executors.secondary_disconnect_retry_interval_seconds": ("executors", 3),
    "tts.enabled": ("tts", True),
    "tts.default_voice": ("tts", "alloy"),
    "tts.cache_ttl_days": ("tts", 30),
    "content.access_tracking_enabled": ("content", True),
    "content.access_tracking_granularity_minutes": ("content", 60),
    "content.trash_retention_days": ("content", 7),
    "content.lifecycle_enabled": ("content", True),
    "content.lifecycle_sweep_minutes": ("content", 60),
    "content.lifecycle_max_trash_per_sweep": ("content", 500),
    "packages.official_store.enabled": ("packages", True),
    "packages.official_store.url": ("packages", "https://store.cognis.run"),
    "federation.mode": ("federation", "open"),
    "federation.trusted_instances": ("federation", []),
    "federation.blocked_instances": ("federation", []),
    "federation.inbound_requests_per_minute": ("federation", 600),
    "federation.principal_requests_per_minute": ("federation", 120),
    "federation.a2a_max_concurrent_tasks_per_agent": ("federation", 2),
    "federation.a2a_tasks_per_principal_per_hour": ("federation", 30),
    "a2a.access_keys_enabled": ("federation", True),
}

_HIDDEN_KEYS: Final[set[str]] = {
    # Kept in storage/default bootstrapping for compatibility. These have no
    # sound restartless runtime consumer and therefore are not advertised.
    "session.stale_after_seconds",
    "session.idle_timeout_seconds",
    "session.max_session_age_seconds",
    "security.max_connections",
    "web.backend",
    # Read-only legacy single-backend defaults. The controller still derives a
    # priority order from an explicitly chosen value while web.search_backends /
    # web.fetch_backends were never written (see cognis.core.web_management).
    # Remove once every executor reads the ordered lists from runtime metadata.
    "web.search_backend",
    "web.fetch_backend",
}

_HOT_KEYS: Final[set[str]] = {
    "session.step_timeout_seconds",
    "session.llm_stream_idle_timeout_seconds",
    "session.llm_stream_max_retries",
    "session.route_failback_idle_seconds",
    "session.memory_instructions_max_tokens",
    "session.core_memories_max_tokens",
    "session.immutable_prefix_repair_cooldown_seconds",
    "session.recall_ttl_seconds",
    "session.optional_recall_timeout_seconds",
    "session.max_tool_calls_per_turn",
    "session.max_llm_cycles_per_turn",
    "session.max_delegation_depth",
    "session.cache_max_entries",
    "decision_engine.inline_max_length",
    "evaluator.timeout_ms",
    "security.non_bypassable_tools",
    "security.api_read_requests_per_minute",
    "security.api_write_requests_per_minute",
    "security.token_ttl_seconds",
    "security.ws_auth_timeout_seconds",
    "federation.mode",
    "federation.trusted_instances",
    "federation.blocked_instances",
    "federation.inbound_requests_per_minute",
    "federation.principal_requests_per_minute",
    "federation.a2a_max_concurrent_tasks_per_agent",
    "federation.a2a_tasks_per_principal_per_hour",
    "a2a.access_keys_enabled",
}

_NEXT_OPERATION_KEYS: Final[set[str]] = {
    "usage.retention_enabled",
    "usage.detail_retention_days",
    "usage.quota_history_retention_days",
    "usage.bookkeeping_retention_days",
    "session.compaction_preserve_turns",
    "session.compaction_max_input_tokens",
    "session.compaction_llm_max_attempts",
    "session.compaction_max_recursion",
    "session.compaction_fallback_enabled",
    "session.long_lived_chat_idle_compaction_seconds",
    "session.long_lived_chat_idle_compaction_min_events",
    "session.max_active_turns_per_user",
    "session.max_queued_messages",
    "session.escalation_timeout_seconds",
    "session.step_request_questions_timeout_seconds",
    "session.prior_thinking_projection_enabled",
    "session.follow_up_context_replay_enabled",
    "managed_conversations.cleanup_retention_days",
    "goal.default_max_turns",
    "loop.default_expiry_days",
    "loop.max_expiry_days",
    "search.display_min_score",
    "security.mfa_policy",
    "security.sso_auto_provision_domains",
    "executors.secondary_assignment_ttl_seconds",
    "executors.secondary_disconnect_retry_seconds",
    "executors.secondary_disconnect_retry_interval_seconds",
    "tts.enabled",
    "tts.default_voice",
    "tts.cache_ttl_days",
    "content.access_tracking_enabled",
    "content.access_tracking_granularity_minutes",
    "content.trash_retention_days",
    "content.lifecycle_enabled",
    "content.lifecycle_sweep_minutes",
    "content.lifecycle_max_trash_per_sweep",
    "packages.official_store.enabled",
    "packages.official_store.url",
}

_NEXT_RUNTIME_KEYS: Final[set[str]] = {
    key for key in _DEFAULT_VALUES if key.startswith(("mcp.", "web."))
} | {
    "usage.enabled",
    "executors.allow_in_process",
    "executors.allow_subprocess",
    "work.source_preview_max_lifetime_seconds",
}

_UNCLASSIFIED_KEYS = (
    set(_DEFAULT_VALUES) - _HIDDEN_KEYS - _HOT_KEYS - _NEXT_OPERATION_KEYS - _NEXT_RUNTIME_KEYS
)
if _UNCLASSIFIED_KEYS:
    raise RuntimeError(f"Settings lack runtime semantics: {sorted(_UNCLASSIFIED_KEYS)}")

_ENUM_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "security.mfa_policy": ("optional", "required"),
    "web.backend": ("direct", "tavily", "brave", "searxng"),
    "web.search_backend": ("direct", "tavily", "brave", "searxng"),
    "web.fetch_backend": ("direct", "tavily", "browser"),
    "web.search_backends": WEB_SEARCH_BACKEND_NAMES,
    "web.fetch_backends": WEB_FETCH_BACKEND_NAMES,
    "web.browser_fetch.wait_until": ("commit", "domcontentloaded", "load", "networkidle"),
    "web.browser_search.engines": WEB_BROWSER_SEARCH_ENGINES,
    "web.browser.human_timing": WEB_HUMAN_TIMING_INTENSITIES,
    "federation.mode": ("open", "allowlist", "off"),
}

_RANGES: Final[dict[str, tuple[int | float | None, int | float | None]]] = {
    "usage.detail_retention_days": (30, 36500),
    "usage.quota_history_retention_days": (1, 36500),
    "usage.bookkeeping_retention_days": (1, 36500),
    "session.max_llm_cycles_per_turn": (1, 1000),
    "goal.default_max_turns": (1, 200),
    "loop.default_expiry_days": (1, 365),
    "loop.max_expiry_days": (1, 365),
    "content.access_tracking_granularity_minutes": (1, 1440),
    "content.trash_retention_days": (1, 90),
    "content.lifecycle_sweep_minutes": (5, 1440),
    "content.lifecycle_max_trash_per_sweep": (1, 10000),
    "session.optional_recall_timeout_seconds": (0.1, None),
    "search.display_min_score": (0.0, 1.0),
    "web.browser_search.parallel": (1, 4),
    "web.browser_search.max_sessions_per_user": (1, 8),
    "web.browser_search.session_idle_seconds": (60, 3600),
    "web.browser_search.min_interval_seconds": (1, 60),
    "web.browser_search.captcha_cooldown_seconds": (60, 86400),
    "web.search_browser_budget_seconds": (10, 300),
    "web.fetch_primary_budget_ratio": (0.1, 0.9),
    "federation.inbound_requests_per_minute": (1, 100_000),
    "federation.principal_requests_per_minute": (1, 100_000),
    "federation.a2a_max_concurrent_tasks_per_agent": (1, 100),
    "federation.a2a_tasks_per_principal_per_hour": (1, 10_000),
}

_DESCRIPTIONS: Final[dict[str, str]] = {
    "usage.enabled": (
        "Enable usage collection, aggregation, pricing and analytics pages. "
        "Requires a controller restart. Disabling preserves stored history."
    ),
    "usage.retention_enabled": (
        "Enable bounded usage-detail archiving and history cleanup after reviewing the retention preview. "
        "Pending, unprojected or repair-blocked facts are preserved; this is not a hard erasure deadline."
    ),
    "usage.detail_retention_days": (
        "Retain content-free attempt and request detail for at least this many days after observation. "
        "UTC-day accounting and verified Cognis session totals remain available."
    ),
    "usage.quota_history_retention_days": "Days to retain quota and credit gauges; these are not spend counters.",
    "usage.bookkeeping_retention_days": "Days to retain completed projection outboxes and maintenance history.",
    "goal.default_max_turns": (
        "Turns a /goal may run before it stops as not met, unless the command sets --max N. "
        "Applies to goals set after the change."
    ),
    "session.step_timeout_seconds": (
        "Default wall-clock timeout for a workflow step; agent execution overrides take precedence."
    ),
    "session.max_tool_calls_per_turn": (
        "Default counted tool-call ceiling for normal turns; secondary delegated agents are unlimited."
    ),
    "session.max_llm_cycles_per_turn": (
        "Maximum LLM request cycles within one turn before work continues automatically."
    ),
    "session.llm_stream_idle_timeout_seconds": (
        "Maximum idle interval while waiting for meaningful LLM stream activity."
    ),
    "session.llm_stream_max_retries": "Maximum retries after a retryable LLM stream failure.",
    "session.route_failback_idle_seconds": "Idle time before probing a higher-priority route target; capped by the serving model's known cache lifetime.",
    "session.max_delegation_depth": "Maximum permitted primary-agent delegation chain depth.",
    "session.cache_max_entries": "Maximum in-memory session-state entries retained by this worker.",
    "session.prior_thinking_projection_enabled": (
        "Let the first request of a turn leave out earlier turns' thinking when it projects "
        "context. Turn off only while upgrading several replicas from a version without it; "
        "once used, roll back by disabling it, not by downgrading below this version."
    ),
    "session.follow_up_context_replay_enabled": (
        "Keep follow-up guidance and turn-local context (task-control snapshots, "
        "interruption recovery) in conversation history after its turn so the next turn "
        "does not rewrite the provider prompt cache. Turn off while old and new controllers "
        "overlap during an upgrade from a version that does not replay turn-local context, "
        "even if that version already has this setting; once used, roll back by disabling "
        "it, not by downgrading below this version."
    ),
    "session.optional_recall_timeout_seconds": (
        "Total timeout for optional per-turn memory search. Core memory bootstrap uses its "
        "separate reliable loading policy."
    ),
    "work.source_preview_max_lifetime_seconds": (
        "Maximum persisted lifetime for bounded, redacted Work source previews. "
        "Keep this value at or below the authoritative Intaris retention period."
    ),
    "decision_engine.inline_max_length": (
        "Maximum message length eligible for deterministic inline classification."
    ),
    "evaluator.timeout_ms": "Wall-clock timeout for the semantic step evaluator.",
    "loop.default_expiry_days": (
        "Days a new /loop keeps firing when it is started without --for. "
        "Values above loop.max_expiry_days are capped to it."
    ),
    "loop.max_expiry_days": "Longest lifetime a /loop may request with --for.",
    "content.access_tracking_enabled": (
        "Record when documents and files were last opened, for the Library and lifecycle rules. "
        "Turning it off keeps the recorded times."
    ),
    "content.access_tracking_granularity_minutes": (
        "A document's last-opened time is written at most once per this many minutes."
    ),
    "content.trash_retention_days": (
        "Days deleted documents and files stay restorable in Trash before their bytes are "
        "removed. Applies to items deleted after the change."
    ),
    "content.lifecycle_enabled": (
        "Run lifecycle rules: monitor rules record what they would do and active rules move "
        "matching content to Trash. Rules and previews stay available while it is off."
    ),
    "content.lifecycle_sweep_minutes": "Minutes between two lifecycle rule sweeps.",
    "content.lifecycle_max_trash_per_sweep": (
        "Most documents, revisions and uploads one lifecycle sweep removes; the rest wait "
        "for the next sweep."
    ),
    "security.non_bypassable_tools": (
        "Tool-name patterns that must always pass through guardrail evaluation."
    ),
    "security.api_read_requests_per_minute": "Per-client API read request rate limit.",
    "security.api_write_requests_per_minute": "Per-client API mutation request rate limit.",
    "security.token_ttl_seconds": "Lifetime assigned to newly issued access and service tokens.",
    "security.ws_auth_timeout_seconds": (
        "Maximum time a new WebSocket connection may remain unauthenticated."
    ),
    "security.mfa_policy": (
        "Require TOTP enrollment at the next password login, or allow users to opt in. "
        "Single sign-on leaves the second factor to the identity provider."
    ),
    "security.sso_auto_provision_domains": (
        "Email domains (example.com) whose people get an account at their first single "
        "sign-on, when the identity provider verified their address. Subdomains are not "
        "included. Empty: only administrators create accounts."
    ),
    "executors.allow_in_process": "Allow new tool runtimes to use the controller process.",
    "executors.allow_subprocess": "Allow new tool runtimes to use local subprocess executors.",
    "packages.official_store.enabled": (
        "Turning this off stops all contact with Cognis Store. Apps you already have keep working."
    ),
    "packages.official_store.url": (
        "Address of Cognis Store: an https origin without a path. Everything fetched from it "
        "must verify against the store keys built into Cognis."
    ),
    "web.search_backend": (
        "Legacy single web search backend. Read-only; use web.search_backends instead."
    ),
    "web.fetch_backend": (
        "Legacy single web fetch backend. Read-only; use web.fetch_backends instead."
    ),
    "web.search_backends": (
        "Priority order of web search backends. web_search tries the first active backend "
        "and falls back to the next one on an error, no results or when the executor "
        "cannot run it; agents may pick any active backend per call. Backends that are "
        "disabled or not configured are skipped."
    ),
    "web.fetch_backends": (
        "Priority order of web fetch backends. web_fetch starts with the first active "
        "backend; agents may pick any active backend per call."
    ),
    "web.browser_search_enabled": (
        "Let web_search query search engines through the executor's real browser. "
        "Executors without a browser skip it."
    ),
    "web.captcha_solving_enabled": (
        "Let web and browser tools solve image captchas (reCAPTCHA, hCaptcha, text captchas) "
        "with the captcha_solving model route. Applies to tool calls that start after the "
        "change."
    ),
    "web.browser_search.engines": (
        "Search engines the browser search backend queries, in order of preference."
    ),
    "web.browser_search.parallel": "Search engines one browser search queries at the same time.",
    "web.browser_search.max_sessions_per_user": (
        "Browser search sessions one person may keep open on an executor."
    ),
    "web.browser_search.session_idle_seconds": (
        "Idle time after which a browser search session closes."
    ),
    "web.browser_search.min_interval_seconds": (
        "Shortest gap between two queries to the same search engine from one session."
    ),
    "web.browser_search.captcha_cooldown_seconds": (
        "How long the browser search backend avoids an engine that showed a captcha."
    ),
    "web.browser.human_timing": (
        "How human the browser's pauses and pacing are for browser search and web_fetch "
        "challenge handling. Off uses fixed values; high is slowest and least robot-like."
    ),
    "web.search_browser_budget_seconds": (
        "Most of a web_search timeout the browser backend may use, so a fallback "
        "backend always has time left."
    ),
    "web.fetch_primary_budget_ratio": (
        "Share of a web_fetch timeout the first attempt may use when a browser fallback "
        "can follow it."
    ),
    "federation.mode": (
        "Which other Cognis instances may federate with this one: open allows all but the "
        "blocked ones, allowlist only the trusted ones, off none. Applies to the next request."
    ),
    "federation.trusted_instances": (
        "Origins (https://host) of trusted instances. In allowlist mode only these may "
        "federate; in open mode people receive their shares without accepting them first. "
        "Instances that trust each other also find each other's people who chose to be listed. "
        "In every mode a trusted instance can sign in its people to the accounts here that "
        "they linked to it."
    ),
    "federation.blocked_instances": (
        "Origins (https://host) that never federate with this instance, in any mode, also "
        "when they are trusted."
    ),
    "federation.inbound_requests_per_minute": (
        "Requests one other instance may send per minute. Every controller replica counts "
        "separately."
    ),
    "federation.principal_requests_per_minute": (
        "Requests one person on another instance may send per minute. Every controller "
        "replica counts separately."
    ),
    "federation.a2a_max_concurrent_tasks_per_agent": (
        "Messages of people on other instances that one agent works on at the same time, on "
        "all controller replicas together. Further ones are rejected."
    ),
    "federation.a2a_tasks_per_principal_per_hour": (
        "Messages one person on another instance may send to agents here per hour, on all "
        "controller replicas together. The owner of the agent pays for the inference."
    ),
    "a2a.access_keys_enabled": (
        "Let agent owners issue access keys, with which programs outside Cognis use one agent "
        "over A2A. Independent of federation: keys work in every federation mode and without a "
        "federation key. Off refuses every request with a key and issuing new ones. Applies to "
        "the next request."
    ),
}

_LABELS: Final[dict[str, str]] = {
    "usage.enabled": "Usage analytics",
    "packages.official_store.enabled": "Use Cognis Store",
    "packages.official_store.url": "Store address",
    "security.sso_auto_provision_domains": "Single sign-on account creation",
    "a2a.access_keys_enabled": "Access keys for programs (A2A)",
}

_NON_NEGATIVE_INT_KEYS: Final[set[str]] = {
    "session.compaction_max_input_tokens",
    "session.immutable_prefix_repair_cooldown_seconds",
    "session.long_lived_chat_idle_compaction_seconds",
    "managed_conversations.cleanup_retention_days",
    "web.browser_fetch.network_idle_after_dom_seconds",
}

_UNITS: Final[dict[str, str]] = {
    key: "seconds"
    for key in _DEFAULT_VALUES
    if key.endswith("_seconds") or key.endswith("_timeout_seconds")
}
_UNITS.update(
    {
        "usage.detail_retention_days": "days",
        "usage.quota_history_retention_days": "days",
        "usage.bookkeeping_retention_days": "days",
        "evaluator.timeout_ms": "milliseconds",
        "managed_conversations.cleanup_retention_days": "days",
        "loop.default_expiry_days": "days",
        "loop.max_expiry_days": "days",
        "tts.cache_ttl_days": "days",
        "content.access_tracking_granularity_minutes": "minutes",
        "content.trash_retention_days": "days",
        "content.lifecycle_sweep_minutes": "minutes",
        "web.rate_limit.tavily_qps": "requests/second",
        "web.rate_limit.brave_qps": "requests/second",
        "web.rate_limit.searxng_qps": "requests/second",
    }
)


OFFICIAL_STORE_ENABLED_KEY: Final = "packages.official_store.enabled"
OFFICIAL_STORE_URL_KEY: Final = "packages.official_store.url"
_INSTANCE_LIST_KEYS: Final = frozenset(
    {"federation.trusted_instances", "federation.blocked_instances"}
)
SSO_AUTO_PROVISION_DOMAINS_KEY: Final = "security.sso_auto_provision_domains"
_EMAIL_DOMAIN: Final = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
)
_MAX_EMAIL_DOMAINS: Final = 200


def _email_domains(key: str, value: object) -> list[str]:
    """Distinct email domains as they follow the ``@``, in lower case."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Setting {key} must be a list of strings")
    if len(value) > _MAX_EMAIL_DOMAINS:
        raise ValueError(f"Setting {key} must have at most {_MAX_EMAIL_DOMAINS} items")
    domains = [item.strip().lower() for item in value]
    for domain in domains:
        if len(domain) > 253 or _EMAIL_DOMAIN.fullmatch(domain) is None:
            raise ValueError(f"Setting {key} items must be email domains such as example.com")
    if len(set(domains)) != len(domains):
        raise ValueError(f"Setting {key} must not contain duplicates")
    return domains


def validate_https_origin(key: str, value: str) -> None:
    """Require an absolute ``https`` origin: no path, query, fragment or credentials."""
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Setting {key} has an invalid port") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or value != value.strip()
        or (port is not None and not 0 < port < 65536)
    ):
        raise ValueError(
            f"Setting {key} must be an https origin without path, query or credentials"
        )


def _canonical_instances(key: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Setting {key} must be a list of strings")
    origins: dict[str, None] = {}
    for item in value:
        try:
            origins[canonicalize_origin(item)] = None
        except InvalidIdentityError as exc:
            # People read this at the address field, agents in the tool result.
            raise ValueError(
                f'"{item}" is not a valid instance address. {exc}. '
                "Use one like https://cognis.example.org, without a path or trailing slash."
            ) from exc
    return list(origins)


def _value_type(value: object) -> SettingValueType:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "string_list"
    return "string"


def _humanize(value: str) -> str:
    return value.replace("_", " ").replace(".", " ").strip().title()


def _build_spec(key: str, category: str, default: object) -> SettingSpec:
    hidden = key in _HIDDEN_KEYS
    if hidden:
        scope: SettingApplicationScope = "hidden"
    elif key in _HOT_KEYS:
        scope = "hot"
    elif key in _NEXT_RUNTIME_KEYS:
        scope = "next_runtime"
    elif key in _NEXT_OPERATION_KEYS:
        scope = "next_operation"
    else:  # guarded by _UNCLASSIFIED_KEYS above
        raise RuntimeError(f"Setting {key} lacks runtime semantics")
    minimum, maximum = _RANGES.get(key, (None, None))
    if isinstance(default, int) and not isinstance(default, bool):
        if key in _NON_NEGATIVE_INT_KEYS:
            minimum = 0
        elif minimum is None:
            minimum = 1
    parts = key.split(".")
    section = parts[1] if len(parts) > 2 else category
    return SettingSpec(
        key=key,
        label=_LABELS.get(key) or _humanize(parts[-1]),
        description=_DESCRIPTIONS.get(key, f"Controls {_humanize(key).lower()}."),
        category=category,
        section=section,
        default=default,
        value_type=_value_type(default),
        application_scope=scope,
        exposed=not hidden,
        options=tuple(_ENUM_KEYS.get(key, ())),
        minimum=minimum,
        maximum=maximum,
        unit=_UNITS.get(key),
        deprecated=hidden,
    )


SETTINGS_REGISTRY: Final[MappingProxyType[str, SettingSpec]] = MappingProxyType(
    {
        key: _build_spec(key, category, default)
        for key, (category, default) in _DEFAULT_VALUES.items()
    }
)

# Compatibility for bootstrap and older imports that expect category/default tuples.
DEFAULT_SETTINGS: Final[MappingProxyType[str, tuple[str, object]]] = MappingProxyType(
    {key: (spec.category, spec.default) for key, spec in SETTINGS_REGISTRY.items()}
)


def known_setting_keys() -> set[str]:
    return set(SETTINGS_REGISTRY)


def exposed_setting_keys() -> set[str]:
    return {key for key, spec in SETTINGS_REGISTRY.items() if spec.exposed}


def get_setting_spec(key: str, *, require_exposed: bool = False) -> SettingSpec:
    spec = SETTINGS_REGISTRY.get(key)
    if spec is None or (require_exposed and not spec.exposed):
        raise ValueError(f"Unknown setting key: {key}")
    return spec


def setting_category(key: str) -> str:
    return get_setting_spec(key, require_exposed=True).category


def normalize_setting_value(key: str, value: Any) -> Any:
    """Return the stored form of a valid value, or raise ``ValueError``."""
    validate_setting_value(key, value)
    if key == SSO_AUTO_PROVISION_DOMAINS_KEY:
        return _email_domains(key, value)
    return _canonical_instances(key, value) if key in _INSTANCE_LIST_KEYS else value


def validate_setting_value(key: str, value: Any) -> None:
    spec = get_setting_spec(key, require_exposed=True)

    if key in _INSTANCE_LIST_KEYS:
        _canonical_instances(key, value)
        return
    if key == SSO_AUTO_PROVISION_DOMAINS_KEY:
        _email_domains(key, value)
        return

    if spec.value_type == "string_list" and spec.options:
        if not isinstance(value, list) or not value:
            raise ValueError(f"Setting {key} must be a non-empty list")
        unknown = [item for item in value if item not in spec.options]
        if unknown:
            allowed = ", ".join(str(option) for option in spec.options)
            raise ValueError(f"Setting {key} items must be one of: {allowed}")
        if len(set(value)) != len(value):
            raise ValueError(f"Setting {key} must not contain duplicates")
        return

    if spec.options:
        if value not in spec.options:
            allowed = ", ".join(str(option) for option in spec.options)
            raise ValueError(f"Setting {key} must be one of: {allowed}")
        return

    expected = spec.default
    if isinstance(expected, bool):
        if not isinstance(value, bool):
            raise ValueError(f"Setting {key} must be a boolean")
        return
    if isinstance(expected, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"Setting {key} must be an integer")
        if spec.minimum is not None and value < spec.minimum:
            if spec.minimum == 1:
                raise ValueError(f"Setting {key} must be greater than zero")
            if spec.minimum == 0:
                raise ValueError(f"Setting {key} must be zero or greater")
            raise ValueError(f"Setting {key} must be at least {spec.minimum}")
        if spec.maximum is not None and value > spec.maximum:
            raise ValueError(f"Setting {key} must be at most {spec.maximum}")
        return
    if isinstance(expected, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Setting {key} must be a number")
        if (
            spec.minimum is not None
            and spec.maximum is not None
            and not spec.minimum <= float(value) <= spec.maximum
        ):
            raise ValueError(f"Setting {key} must be between {spec.minimum} and {spec.maximum}")
        if spec.minimum is not None and float(value) < spec.minimum:
            raise ValueError(f"Setting {key} must be at least {spec.minimum}")
        if spec.maximum is not None and float(value) > spec.maximum:
            raise ValueError(f"Setting {key} must be at most {spec.maximum}")
        return
    if isinstance(expected, str):
        if not isinstance(value, str):
            raise ValueError(f"Setting {key} must be a string")
        if key == OFFICIAL_STORE_URL_KEY:
            validate_https_origin(key, value)
        return
    if isinstance(expected, list):
        if not isinstance(value, list):
            raise ValueError(f"Setting {key} must be a list")
        if (
            expected
            and all(isinstance(item, str) for item in expected)
            and not all(isinstance(item, str) for item in value)
        ):
            raise ValueError(f"Setting {key} must be a list of strings")
        return
