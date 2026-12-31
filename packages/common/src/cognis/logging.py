"""Structured logging with content redaction.

All logging in Cognis goes through this module. It configures JSON-formatted
output with correlation context propagation and a field-allowlist redaction
filter that prevents PII/content leakage.

Logs MUST NOT contain: message content, tool call arguments or results,
memory content, secret values, raw LLM prompts or completions.

Logs MAY contain: IDs, tool names (not args), model names, token counts,
latencies, status codes, error categories, decision outcomes.
"""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, cast

from cognis import json_codec as json
from cognis.sent_credentials import redact_sent_credentials

# Correlation context variables — set per-request/turn
correlation_conversation_id: ContextVar[str | None] = ContextVar(
    "correlation_conversation_id", default=None
)
correlation_session_id: ContextVar[str | None] = ContextVar("correlation_session_id", default=None)
correlation_agent_id: ContextVar[str | None] = ContextVar("correlation_agent_id", default=None)
correlation_user_id: ContextVar[str | None] = ContextVar("correlation_user_id", default=None)
correlation_request_id: ContextVar[str | None] = ContextVar("correlation_request_id", default=None)

# Fields that are NEVER allowed in log output — redacted if present.
# This is the security boundary: anything not on the allowlist is stripped.
REDACTED_FIELDS: frozenset[str] = frozenset(
    {
        "content",
        "message_content",
        "arguments",
        "tool_args",
        "tool_arguments",
        "result",
        "tool_result",
        "output",
        "prompt",
        "completion",
        "messages",
        "memory",
        "memory_content",
        "recall_results",
        "remember_payload",
        "secret_value",
        "password",
        "password_hash",
        "token",
        "api_key",
        "encrypted_value",
        "plaintext",
    }
)

REDACTION_PLACEHOLDER = "[REDACTED]"
_COGNIS_HANDLER_MARKER = "_cognis_configured_handler"


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return _redact_dict(value)
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_sent_credentials(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    # Written with ``str`` anyway; an exception or a URL object can hold a sent credential.
    return redact_sent_credentials(str(value))


def _redact_dict(data: dict[Any, Any]) -> dict[Any, Any]:
    """Recursively redact sensitive fields, and credentials sent to providers, from a dict.

    Keys too: an upstream mapping can use a sent credential as a key.
    """
    result: dict[Any, Any] = {}
    for key, value in data.items():
        name = _redact_value(key)
        if isinstance(key, str) and key.lower() in REDACTED_FIELDS:
            result[name] = REDACTION_PLACEHOLDER
        else:
            result[name] = _redact_value(value)
    return result


class JSONFormatter(logging.Formatter):
    """JSON log formatter with correlation context and content redaction."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sent_credentials(record.getMessage()),
        }

        # Add correlation context from context vars
        for ctx_var, key in [
            (correlation_conversation_id, "conversation_id"),
            (correlation_session_id, "session_id"),
            (correlation_agent_id, "agent_id"),
            (correlation_user_id, "user_id"),
            (correlation_request_id, "request_id"),
        ]:
            value = ctx_var.get()
            if value is not None:
                log_entry[key] = value

        # Add extra fields from the log record, with redaction
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            redacted = _redact_dict(cast(dict[str, Any], extra_data))
            log_entry.update(redacted)

        # Add exception info if present
        if record.exc_info and record.exc_info[1] is not None:
            # Provider errors can echo the key that was sent.
            log_entry["exception"] = {
                "type": type(record.exc_info[1]).__name__,
                "message": redact_sent_credentials(str(record.exc_info[1])),
            }

        return json.dumps(log_entry, default=str)


class TextFormatter(logging.Formatter):
    """Human-readable text formatter for local development."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).strftime("%H:%M:%S")
        level = record.levelname.ljust(5)
        name = record.name.removeprefix("cognis.")
        msg = redact_sent_credentials(record.getMessage())

        # Add correlation context
        ctx_parts = []
        for ctx_var, key in [
            (correlation_session_id, "ses"),
            (correlation_agent_id, "agt"),
        ]:
            value = ctx_var.get()
            if value is not None:
                ctx_parts.append(f"{key}={value}")

        # Add extra_data fields inline
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            redacted = _redact_dict(cast(dict[str, Any], extra_data))
            for key, value in redacted.items():
                ctx_parts.append(f"{key}={value}")

        ctx = f" ({', '.join(ctx_parts)})" if ctx_parts else ""
        line = f"{ts} {level} [{name}] {msg}{ctx}"

        if record.exc_info and record.exc_info[1] is not None:
            line += (
                f"\n  {type(record.exc_info[1]).__name__}: "
                f"{redact_sent_credentials(str(record.exc_info[1]))}"
            )

        return line


class RedactingFormatter(logging.Formatter):
    """A plain-text formatter that never writes a credential sent to a provider."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_sent_credentials(super().format(record))


def setup_logging(level: str = "info", fmt: str = "json") -> None:
    """Configure root logging with the appropriate formatter.

    Args:
        level: Log level (debug, info, warning, error, critical).
        fmt: Log format — "json" for structured output, "text" for human-readable.
    """
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Replace only handlers installed by this function. Test capture, platform
    # logging, and embedding applications can attach their own root handlers.
    for handler in root.handlers[:]:
        if getattr(handler, _COGNIS_HANDLER_MARKER, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    setattr(handler, _COGNIS_HANDLER_MARKER, True)
    if fmt == "json":
        handler.setFormatter(JSONFormatter())
    else:
        handler.setFormatter(TextFormatter())

    root.addHandler(handler)

    # Suppress noisy third-party loggers and force them through our formatter.
    # LiteLLM uses PascalCase logger names internally.
    for name in (
        "httpx",
        "httpcore",
        "litellm",
        "LiteLLM",
        "LiteLLM Router",
        "LiteLLM Proxy",
    ):
        third_party = logging.getLogger(name)
        third_party.setLevel(logging.WARNING)
        third_party.handlers.clear()
        third_party.propagate = True

    # Silence LiteLLM's own console debug output
    try:
        import litellm as _litellm

        _litellm.suppress_debug_info = True
    except ImportError:
        pass

    # Uvicorn: keep access logs at WARNING, error logs at our level
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a logger instance. Use this instead of logging.getLogger() directly."""
    return logging.getLogger(name)
