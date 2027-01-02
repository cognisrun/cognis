"""Sign-in that creates the subscription token of a Claude Code harness provider.

The token is the one `claude setup-token` prints. It goes into the stored secret the provider
names in ``auth_config``, where a pasted token goes, so the harness reads it unchanged. A small
record next to it says that a sign-in wrote it and when it expires; the token itself carries
no expiry, and a token pasted later into the same secret must not count as signed in.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from cognis import json_codec as json
from cognis.providers.llm.anthropic_subscription import (
    ANTHROPIC_SUBSCRIPTION_SECRET_PREFIX,
    CLAUDE_CODE_USAGE_SCOPE,
)
from cognis.providers.llm.chatgpt_oauth import CHATGPT_OAUTH_SECRET_PREFIX

# The sign-in record and a started sign-in; Cognis owns both, agents may not change them.
SECRET_PREFIX = "llm_oauth_claude_code"
# Secrets other sign-ins keep for themselves; a token written over one would break it.
_SIGN_IN_PREFIXES = (
    SECRET_PREFIX,
    ANTHROPIC_SUBSCRIPTION_SECRET_PREFIX,
    CHATGPT_OAUTH_SECRET_PREFIX,
)


def token_secret_name(provider: Any) -> str:
    """The stored secret the harness reads the subscription token from."""

    auth = dict(provider.config or {}).get("auth_config")
    name = auth.get("secret_name") if isinstance(auth, dict) else None
    if not isinstance(auth, dict) or auth.get("mode") != "secret" or not isinstance(name, str):
        raise ValueError(
            "Signing in needs a Claude Code provider that reads its token from a stored credential"
        )
    if not name.strip():
        raise ValueError("Save the provider before signing in")
    if name.startswith(_SIGN_IN_PREFIXES):
        raise ValueError("Cognis keeps this credential for another sign-in; choose another one")
    # Verbatim: the harness reads exactly this name.
    return name


def record_secret_name(provider: Any) -> str:
    """The secret that records the sign-in of ``provider``."""

    return f"{SECRET_PREFIX}_signin_{provider.provider_id}"


def pending_secret_name(provider: Any) -> str:
    """The secret that holds a started sign-in until its code comes back."""

    # A different infix than the record, so no provider ID can make the two names meet.
    return f"{SECRET_PREFIX}_pending_{provider.provider_id}"


def secret_description(provider: Any) -> str:
    """Description of the token secret a sign-in writes."""

    return f"Claude Code subscription token of LLM provider {provider.provider_id}"


def token_digest(token: str) -> str:
    """Identify a token without keeping a second copy of it."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def sign_in_record(token_record: dict[str, Any], secret_name: str) -> dict[str, Any]:
    """Describe the token a sign-in stored in ``secret_name``, and what Anthropic granted."""

    expires_at = token_record.get("expires_at")
    return {
        "secret_name": secret_name,
        "token_sha256": token_digest(str(token_record["access_token"])),
        "expires_at": float(expires_at) if isinstance(expires_at, int | float) else None,
        "signed_in_at": time.time(),
        "granted_scopes": token_record.get("granted_scopes"),
        "expires_in": token_record.get("expires_in"),
    }


def can_read_usage(record: dict[str, Any]) -> bool:
    """Whether Anthropic granted the signed-in token the scope the usage endpoint needs.

    Records of sign-ins that did not ask for it, or whose response named no scope, cannot.
    """

    scopes = record.get("granted_scopes")
    return isinstance(scopes, list) and CLAUDE_CODE_USAGE_SCOPE in scopes


def parse_sign_in_record(raw: str) -> dict[str, Any] | None:
    """Return a stored sign-in record, or ``None`` when it is not one."""

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("token_sha256"), str):
        return None
    return payload


def signed_in_status(
    record: dict[str, Any], secret_name: str, token: str | None, *, now: float
) -> str | None:
    """``authorized`` or ``token_expired`` when ``secret_name`` holds the token the sign-in stored."""

    if record.get("secret_name") != secret_name:
        return None
    if token is None or token_digest(token) != record["token_sha256"]:
        return None
    expires_at = record.get("expires_at")
    if isinstance(expires_at, int | float) and expires_at <= now:
        return "token_expired"
    return "authorized"
