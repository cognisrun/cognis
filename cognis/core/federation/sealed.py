"""What a browser keeps for this instance between two steps of a sign-in.

Nobody is signed in yet, so storing the steps here would let strangers fill the database.
The browser holds them in a cookie instead, which it can neither read nor change. That also
binds them to the browser, and any controller of the instance can open them.
"""

from __future__ import annotations

import os
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel, ConfigDict

from cognis import json_codec as json
from cognis.core.federation.tokens import Clock
from cognis.core.federation.wire import decode_base64url, encode_base64url

_NONCE_BYTES = 12


class SealedStep(BaseModel):
    """Base of everything that is sealed. ``expires_at`` is Unix time."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    expires_at: int


class Sealer:
    """Encrypts steps with a key of its own, derived from the shared secrets key."""

    def __init__(self, secret: bytes, *, clock: Clock = time.time) -> None:
        """``secret`` is the same for all controllers of the instance."""
        key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"cognis/home-login/v1"
        ).derive(secret)
        self._cipher = AESGCM(key)
        self._clock = clock

    def expiry(self, seconds: int) -> int:
        """Return the ``expires_at`` of a step that is open for that long from now."""
        return int(self._clock()) + seconds

    def seal(self, step: SealedStep) -> str:
        """Return the step as text for a cookie."""
        nonce = os.urandom(_NONCE_BYTES)
        content = step.model_dump_json().encode()
        return encode_base64url(nonce + self._cipher.encrypt(nonce, content, _purpose(type(step))))

    def open[T: SealedStep](self, kind: type[T], value: str | None) -> T | None:
        """Return a step of this kind that was sealed here and is still open."""
        if value is None:
            return None
        try:
            data = decode_base64url(value)
            content = self._cipher.decrypt(data[:_NONCE_BYTES], data[_NONCE_BYTES:], _purpose(kind))
            # During an upgrade another release may have sealed it, with other fields.
            step = kind.model_validate(json.loads(content))
        except (ValueError, InvalidTag):
            return None
        return step if self._clock() < step.expires_at else None


def _purpose(kind: type[SealedStep]) -> bytes:
    """Authenticated with the content, so one kind of step cannot pass for another."""
    return kind.__name__.encode()
