"""Single sign-on: the browser-carried login state and account resolution.

Owned state: ``user_sso_identities`` rows and, for an account created at a first
sign-in, its ``users`` row. Both are written inside the caller's transaction and
committed by the caller together with the browser session. This module does no
external I/O.

Idempotency: two first sign-ins of one identity race on the table's unique
constraints. The loser's flush fails with ``IntegrityError``; the caller rolls
back and resolves once more, which then finds the winner's rows.
"""

from __future__ import annotations

import base64
import hmac
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from cognis import json_codec as json
from cognis.providers.auth.oidc import OidcIdentity
from cognis.settings_schema import SSO_AUTO_PROVISION_DOMAINS_KEY, SSO_AUTO_PROVISION_KEY
from cognis.store.models import User
from cognis.store.queries import create_user, get_setting_value, get_user
from cognis.store.sso_identities import (
    create_sso_identity,
    find_users_by_email_ignoring_case,
    get_sso_identity,
    get_user_sso_identity,
)

LOGIN_STATE_TTL_SECONDS: Final = 600
# Keeps the sealed cookie well below the 4 KiB a browser stores.
_MAX_RETURN_PATH_LENGTH: Final = 1024
_MAX_SEALED_STATE_LENGTH: Final = 3072
_CLOCK_SKEW_SECONDS: Final = 60
_SYSTEM_ROLE: Final = "system"
_EMAIL: Final = TypeAdapter(EmailStr)

SsoOutcome = Literal["known", "linked", "created"]
# Every reason a sign-in can end with on the login page (``/login?sso_error=``).
# The UI has a message for each one, and the security specification a row.
SsoErrorCode = Literal[
    "unavailable",
    "provider_denied",
    "expired",
    "email_missing",
    "email_unverified",
    "not_provisioned",
    "account_disabled",
    "identity_conflict",
    "rate_limited",
]


class SsoLoginError(Exception):
    """A provider identity may not sign in.

    ``code`` is the reason the login page shows. ``reason`` is a content-free
    label for logs.
    """

    def __init__(self, code: SsoErrorCode, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class SsoLoginState:
    """What the callback needs from the request that started the sign-in."""

    state: str
    nonce: str
    code_verifier: str
    return_to: str


@dataclass(frozen=True)
class SsoAccount:
    """The account a provider identity signs in to, and how it was found."""

    user: User
    outcome: SsoOutcome


class SsoLoginStateCodec:
    """Seal the login state for the cookie the browser carries to the callback.

    The value is encrypted and authenticated with a key derived from the Cognis
    secrets key. Every controller replica can open it, and the browser can
    neither read the PKCE verifier nor change the return path.
    """

    def __init__(
        self,
        key_material: bytes,
        *,
        issuer: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._aead = AESGCM(hmac.digest(key_material, b"cognis.sso.login-state.v1", "sha256"))
        # A state sealed for another provider never opens.
        self._aad = b"cognis/sso-login-state/v1\n" + issuer.encode()
        self._clock = clock

    def seal(self, state: SsoLoginState) -> str:
        """Return the cookie value for a sign-in that starts now."""
        payload = json.encode(
            {
                "s": state.state,
                "n": state.nonce,
                "v": state.code_verifier,
                "r": state.return_to,
                "t": int(self._clock()),
            }
        )
        nonce = os.urandom(12)
        sealed = nonce + self._aead.encrypt(nonce, payload, self._aad)
        return base64.urlsafe_b64encode(sealed).rstrip(b"=").decode("ascii")

    def open(self, value: str | None) -> SsoLoginState | None:
        """Return the state, or ``None`` when it is missing, forged or too old."""
        if not value or len(value) > _MAX_SEALED_STATE_LENGTH:
            return None
        try:
            sealed = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            payload = json.decode(self._aead.decrypt(sealed[:12], sealed[12:], self._aad))
        except (ValueError, InvalidTag):
            return None
        if not isinstance(payload, dict):
            return None
        issued_at = payload.get("t")
        fields = [
            field
            for field in (payload.get(name) for name in ("s", "n", "v", "r"))
            if isinstance(field, str) and field
        ]
        if isinstance(issued_at, bool) or not isinstance(issued_at, int) or len(fields) != 4:
            return None
        age = self._clock() - issued_at
        if not -_CLOCK_SKEW_SECONDS <= age <= LOGIN_STATE_TTL_SECONDS:
            return None
        state, nonce, code_verifier, return_to = fields
        return SsoLoginState(
            state=state, nonce=nonce, code_verifier=code_verifier, return_to=return_to
        )


def safe_return_path(raw: str | None) -> str:
    """Return ``raw`` when it is a path on this site, otherwise ``/``.

    A sign-in must never end on another site: only an absolute path is kept, and
    nothing a browser could read as a host (``//host``, ``/\\host``).
    """
    if (
        not raw
        or len(raw) > _MAX_RETURN_PATH_LENGTH
        or not raw.startswith("/")
        or raw.startswith("//")
        or "\\" in raw
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in raw)
    ):
        return "/"
    return raw


def states_match(expected: str, presented: str | None) -> bool:
    """Compare the ``state`` the provider returned with the sealed one."""
    return presented is not None and hmac.compare_digest(expected.encode(), presented.encode())


async def resolve_sso_account(
    session: AsyncSession,
    identity: OidcIdentity,
    *,
    trust_unverified_email: bool,
) -> SsoAccount:
    """Find, link or create the account of a validated provider identity.

    The account is found by ``(issuer, subject)``. Only a first sign-in looks at
    the email, and only at one the provider verified: it links an existing
    account or, when the administrator allows it, creates one.
    """
    known = await get_sso_identity(session, issuer=identity.issuer, subject=identity.subject)
    if known is not None:
        user = await get_user(session, known.user_email)
        if user is None:
            # The foreign key removes the identity with its user.
            raise SsoLoginError("not_provisioned", "linked_user_missing")
        _require_usable(user)
        known.last_login_at = datetime.now(UTC)
        return SsoAccount(user=user, outcome="known")

    email = identity.email
    if email is None:
        raise SsoLoginError("email_missing", "email_claim_missing")
    if not (identity.email_verified or trust_unverified_email):
        raise SsoLoginError("email_unverified", "email_not_verified")

    user = await _user_with_email(session, email)
    if user is not None:
        _require_usable(user)
        other = await get_user_sso_identity(session, issuer=identity.issuer, user_email=user.email)
        if other is not None:
            # The account belongs to another person at this provider, or the
            # provider recreated this person. An administrator decides which.
            raise SsoLoginError("identity_conflict", "account_linked_to_other_subject")
        await create_sso_identity(
            session, issuer=identity.issuer, subject=identity.subject, user_email=user.email
        )
        return SsoAccount(user=user, outcome="linked")

    if await get_setting_value(session, SSO_AUTO_PROVISION_KEY, False) is not True:
        raise SsoLoginError("not_provisioned", "auto_provision_off")
    account_email = _new_account_email(email)
    if account_email is None:
        raise SsoLoginError("email_missing", "email_claim_invalid")
    allowed = await get_setting_value(session, SSO_AUTO_PROVISION_DOMAINS_KEY, [])
    if not _domain_allowed(account_email, allowed):
        raise SsoLoginError("not_provisioned", "email_domain_not_allowed")
    user = await create_user(
        session, email=account_email, name=identity.name, password_hash=None, role="user"
    )
    await create_sso_identity(
        session, issuer=identity.issuer, subject=identity.subject, user_email=user.email
    )
    return SsoAccount(user=user, outcome="created")


def _require_usable(user: User) -> None:
    if user.role == _SYSTEM_ROLE:
        raise SsoLoginError("not_provisioned", "system_account")
    if not user.is_active:
        raise SsoLoginError("account_disabled", "account_disabled")


async def _user_with_email(session: AsyncSession, email: str) -> User | None:
    """The account an email names. Letter case is ignored unless that is ambiguous."""
    candidates = await find_users_by_email_ignoring_case(session, email)
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    exact = [user for user in candidates if user.email == email]
    if len(exact) == 1:
        return exact[0]
    raise SsoLoginError("identity_conflict", "email_matches_several_accounts")


def _new_account_email(email: str) -> str | None:
    """The email of a new account: valid for every API that takes one, in lower case."""
    try:
        return str(_EMAIL.validate_python(email)).lower()
    except ValidationError:
        return None


def _domain_allowed(email: str, allowed: object) -> bool:
    """An empty list allows every domain."""
    domains = (
        {item.strip().casefold() for item in allowed if isinstance(item, str) and item.strip()}
        if isinstance(allowed, list)
        else set()
    )
    return not domains or email.rsplit("@", 1)[-1].casefold() in domains
