"""TOTP code generation shared by credential providers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cognis.models.credential import CredentialAccessError

_TOTP_ALGORITHMS = {
    "sha1": hashlib.sha1,
    "sha256": hashlib.sha256,
    "sha512": hashlib.sha512,
}


def totp_payload_from_uri(value: str) -> dict[str, Any]:
    """Build a ``generate_totp`` payload from a base32 secret or an ``otpauth://`` URI."""

    stripped = value.strip()
    if "://" not in stripped:
        return {"secret": stripped}
    parts = urlsplit(stripped)
    if parts.scheme.lower() != "otpauth" or parts.netloc.lower() != "totp":
        raise CredentialAccessError("credential_invalid", "Unsupported TOTP URI type")
    query = {key.lower(): values[0] for key, values in parse_qs(parts.query).items() if values}
    payload: dict[str, Any] = {"secret": query.get("secret", "")}
    for name in ("digits", "period", "algorithm"):
        if name in query:
            payload[name] = query[name]
    return payload


def generate_totp(payload: dict[str, Any]) -> str:
    """Generate a TOTP code from an encrypted totp_seed credential payload."""

    secret = str(payload.get("secret") or payload.get("seed") or "").strip().replace(" ", "")
    if not secret:
        raise CredentialAccessError(
            "credential_field_not_found",
            "TOTP seed credential is missing secret",
            field="secret",
        )
    try:
        digits = int(payload.get("digits") or 6)
        period = int(payload.get("period") or 30)
    except (TypeError, ValueError) as exc:
        raise CredentialAccessError(
            "credential_invalid",
            "TOTP digits and period must be integers",
        ) from exc
    if digits < 6 or digits > 10:
        raise CredentialAccessError(
            "credential_invalid",
            "TOTP digits must be between 6 and 10",
            field="digits",
        )
    if period <= 0:
        raise CredentialAccessError(
            "credential_invalid",
            "TOTP period must be positive",
            field="period",
        )
    algorithm = str(payload.get("algorithm") or "sha1").lower().replace("-", "")
    digest = _TOTP_ALGORITHMS.get(algorithm)
    if digest is None:
        raise CredentialAccessError(
            "credential_invalid",
            f"Unsupported TOTP algorithm: {algorithm}",
            field="algorithm",
        )
    try:
        padded_secret = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
        key = base64.b32decode(padded_secret, casefold=True)
    except Exception as exc:
        raise CredentialAccessError(
            "credential_invalid",
            "TOTP seed is not valid base32",
            field="secret",
        ) from exc
    counter = int(time.time() // period)
    hmac_digest = hmac.new(key, struct.pack(">Q", counter), digest).digest()
    offset = hmac_digest[-1] & 0x0F
    code_int = struct.unpack(">I", hmac_digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)
