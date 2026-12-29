"""Web backend configuration: readiness checks and backend priority order."""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from typing import Any, Literal

from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.settings_schema import (
    DEFAULT_SETTINGS,
    DEFAULT_WEB_FETCH_BACKENDS,
    DEFAULT_WEB_SEARCH_BACKENDS,
    WEB_FETCH_BACKEND_NAMES,
    WEB_SEARCH_BACKEND_NAMES,
    validate_setting_value,
)
from cognis.store import queries

logger = logging.getLogger(__name__)

WebAxis = Literal["search", "fetch"]

_AXES: dict[WebAxis, tuple[str, str, tuple[str, ...], tuple[str, ...]]] = {
    "search": (
        "web.search_backends",
        "web.search_backend",
        WEB_SEARCH_BACKEND_NAMES,
        DEFAULT_WEB_SEARCH_BACKENDS,
    ),
    "fetch": (
        "web.fetch_backends",
        "web.fetch_backend",
        WEB_FETCH_BACKEND_NAMES,
        DEFAULT_WEB_FETCH_BACKENDS,
    ),
}


async def configured_web_backends(session: Any, secrets: Any) -> dict[str, bool]:
    configured = {"tavily": False, "brave": False}
    if secrets is not None:
        for backend in configured:
            try:
                await secrets.get_secret(f"{backend}_api_key", SYSTEM_USER_EMAIL)
                configured[backend] = True
            except Exception:
                pass
    url = await queries.get_setting_value(session, "web.searxng_url", "")
    configured["searxng"] = bool(isinstance(url, str) and url.strip())
    return configured


def _valid_order(value: object, names: tuple[str, ...]) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, str) and item in names for item in value):
        return None
    if len(set(value)) != len(value):
        return None
    return list(value)


async def configured_web_backend_order(session: Any, axis: WebAxis) -> list[str]:
    """Return the configured priority order for one axis, before availability filtering.

    ``web.search_backends`` / ``web.fetch_backends`` win once written (bootstrap
    seeds them with the default and no ``updated_by``). Until then, a legacy
    ``web.search_backend`` / ``web.fetch_backend`` chosen by the user moves that
    backend to the front of the default order. The legacy derivation can be
    removed together with the hidden legacy keys.
    """
    list_key, legacy_key, names, default = _AXES[axis]
    row = await queries.get_setting(session, list_key)
    if row is not None:
        order = _valid_order(row.value, names)
        if order is not None and (row.updated_by is not None or order != list(default)):
            return order
    legacy = await queries.get_setting_value(session, legacy_key, "direct")
    if isinstance(legacy, str) and legacy in names and legacy != "direct":
        return [legacy, *(name for name in default if name != legacy)]
    return list(default)


WEB_BROWSER_KNOB_KEYS: tuple[str, ...] = (
    "web.browser_search.engines",
    "web.browser_search.parallel",
    "web.browser_search.max_sessions_per_user",
    "web.browser_search.session_idle_seconds",
    "web.browser_search.min_interval_seconds",
    "web.browser_search.captcha_cooldown_seconds",
    "web.browser.human_timing",
    "web.search_browser_budget_seconds",
    "web.fetch_primary_budget_ratio",
)


def web_knob_metadata_key(setting_key: str) -> str:
    """Runtime metadata key the executor reads a browser/budget knob from."""
    return setting_key.replace(".", "_")


async def web_browser_knobs(session: Any) -> dict[str, Any]:
    """Stored browser-search and budget knobs, each its default when unset or invalid.

    A stored value outside the schema (written before a range existed, or by
    hand) is replaced by the default instead of reaching the executor.
    """
    values: dict[str, Any] = {}
    for key in WEB_BROWSER_KNOB_KEYS:
        default = DEFAULT_SETTINGS[key][1]
        raw = await queries.get_setting_value(session, key, default)
        try:
            validate_setting_value(key, raw)
        except ValueError:
            logger.warning("web: ignoring invalid stored setting %s", key)
            raw = default
        values[key] = raw
    return values


def active_web_backends(order: Sequence[str], available: Collection[str]) -> list[str]:
    """Filter a priority order to backends that are enabled and configured.

    The result can be empty: a backend the administrator left out of the
    order is never added back, so the tool then reports that nothing is active.
    """
    return [name for name in order if name in available]
