"""What a harness reported about its account's limits, shared by every replica.

Claude Code reports a limit window only in a rate-limit event, sent when the state of
a limit changes. A token without the ``user:profile`` scope (a setup-token, an older
sign-in) cannot read the OAuth usage endpoint; for it the last report of each window is
the only source, and it must outlive the replica that served the request. Configured Redis keeps one hash per provider and
account (the credential fingerprint): the latest report and one field per window, so a
report never overwrites another window and a late report of an earlier credential never
touches the current one's. Memory is used only when Redis is unconfigured. Recording is
best effort and never fails a request; a failed read raises.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from cognis.core.redis_service import RedisService, RedisUnavailableError
from cognis.providers.llm.anthropic_usage import harness_rate_limit_report
from cognis.providers.llm.harness_contracts import HarnessRateLimitEvent

logger = logging.getLogger(__name__)

# A weekly window and its reset; a report older than that describes no current window.
_TTL_SECONDS = 8 * 24 * 60 * 60
_RECORD_SCRIPT = """
redis.call('HSET', KEYS[1], 'report', ARGV[1])
if ARGV[2] ~= '' then redis.call('HSET', KEYS[1], 'window:' .. ARGV[2], ARGV[3]) end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[4]))
return 'ok'
"""
_READ_SCRIPT = "return redis.call('HGETALL', KEYS[1])"


def _key(provider_id: str, account: str) -> str:
    return f"cognis:inference:harness-limits:{provider_id}:{account}"


class HarnessRateLimits:
    """The latest limit windows a harness reported, per provider and account."""

    def __init__(self, redis: RedisService | None = None) -> None:
        self._redis = redis if redis is not None and redis.configured else None
        self._snapshots: dict[tuple[str, str], dict[str, Any]] = {}

    async def record(self, provider_id: str, account: str, event: HarnessRateLimitEvent) -> None:
        """Keep the report and the window it names, beside the account's other windows."""
        window, report = harness_rate_limit_report(event)
        if self._redis is None:
            previous = self._snapshots.get((provider_id, account))
            windows = dict(previous["windows"]) if previous is not None else {}
            if window is not None:
                windows[window[0]] = window[1]
            self._snapshots[provider_id, account] = {**report, "windows": windows}
            return
        name, reported = window if window is not None else ("", None)
        result = await self._redis.eval(
            _RECORD_SCRIPT,
            keys=[_key(provider_id, account)],
            args=[json.dumps(report), name, json.dumps(reported), _TTL_SECONDS],
        )
        if result not in {"ok", b"ok"}:
            logger.warning(
                "Harness rate-limit report not recorded",
                extra={"extra_data": {"provider_id": provider_id, "window": event.window}},
            )

    async def read(self, provider_id: str, account: str) -> dict[str, Any] | None:
        """Return the latest report and the windows, or ``None`` before any report."""
        if self._redis is None:
            return self._snapshots.get((provider_id, account))
        raw = await self._redis.eval(_READ_SCRIPT, keys=[_key(provider_id, account)])
        if not isinstance(raw, (list, tuple)):
            raise RedisUnavailableError("Harness rate limits unavailable")
        fields = {
            (key.decode() if isinstance(key, bytes) else str(key)): (
                value.decode() if isinstance(value, bytes) else str(value)
            )
            for key, value in zip(raw[::2], raw[1::2], strict=True)
        }
        if "report" not in fields:
            return None
        return {
            **json.loads(fields["report"]),
            "windows": {
                key.removeprefix("window:"): json.loads(value)
                for key, value in fields.items()
                if key.startswith("window:")
            },
        }
