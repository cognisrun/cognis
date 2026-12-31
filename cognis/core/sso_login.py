"""Single sign-on: the round trip through an identity provider, and whose account it opens.

Owned state: ``user_sso_identities`` rows, and for an account created at a first sign-in its
``users`` row. Both are written inside the caller's transaction, which the caller commits
together with the session it issues. The attempt itself is not stored: the browser carries
it sealed (``core/federation/sealed.py``), so any controller replica can finish it.

A sign-in finds the account by the provider's ``(issuer, subject)``. Only a first sign-in
looks at the email, and only at one the provider verified. It links an account without a
password, which an administrator created for single sign-on, or creates one for a domain an
administrator listed. An account with a password is linked only by its owner, signed in with
the password and second factor (:meth:`SsoLogins.start_linking`): otherwise single sign-on
would get past that second factor.

Native apps (the macOS companion) cannot keep the browser's cookie: their sign-in runs in a
system web authentication session. They send the S256 challenge of a secret they keep; the
callback hands them the sealed result in a redirect to ``NATIVE_CALLBACK``, and only the
secret opens it again (:meth:`SsoLogins.returned`).
"""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Literal
from urllib.parse import urlencode

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.login_protocol import code_challenge, new_secret
from cognis.core.federation.sealed import SealedStep, Sealer
from cognis.logging import get_logger
from cognis.mfa import revoke_user_auth_sessions
from cognis.providers.auth.sso import SsoIdentity, SsoProvider, SsoProviderError
from cognis.security import RequestRateLimiter
from cognis.settings_schema import SSO_AUTO_PROVISION_DOMAINS_KEY
from cognis.store.models import User, UserSsoIdentity
from cognis.store.queries import create_user, get_setting_value, lock_user
from cognis.store.sso_identities import (
    create_identity,
    delete_identity,
    identity_for,
    user_identities,
    user_identity,
    users_with_email,
)

logger = get_logger(__name__)

# How long the person may take at the provider, and the web app or native app after that.
ATTEMPT_SECONDS: Final = 600
RETURN_SECONDS: Final = 120
# Finished sign-ins one client address may bring per minute; each costs a token request.
FINISHES_PER_MINUTE: Final = 20
# Where a native app's web authentication session ends. Only that session sees it.
NATIVE_CALLBACK: Final = "cognis-sso://done"
_MAX_RETURN_PATH_LENGTH: Final = 1024
_MAX_CODE_LENGTH: Final = 4096
# Browsers keep cookies of up to 4096 bytes, name and attributes included.
_MAX_COOKIE_VALUE: Final = 3800
_HANDOFF_SECRET_LENGTHS: Final = range(43, 129)
_EMAIL: Final = TypeAdapter(EmailStr)

SsoErrorCode = Literal[
    "not_found",
    "unavailable",
    "provider_denied",
    "cancelled",
    "expired",
    "email_missing",
    "email_unverified",
    "not_provisioned",
    "password_account",
    "account_disabled",
    "identity_conflict",
    "identity_taken",
    "already_linked",
    "last_sign_in_method",
    "rate_limited",
]
SsoOutcome = Literal["known", "linked", "created"]

# What the person is told, by code. The web app has the same texts for codes that come back
# in an address (``/login?sso=failed&reason=``).
_MESSAGES: Final[dict[SsoErrorCode, str]] = {
    "not_found": "This sign-in method is not available here.",
    "unavailable": "{provider} is not available right now. Try again in a moment.",
    "provider_denied": "{provider} refused the sign-in.",
    "cancelled": "You cancelled the sign-in at {provider}.",
    "expired": "This sign-in took too long or began in another browser. Start again.",
    "email_missing": "{provider} did not share your email address, so Cognis cannot find your "
    "account.",
    "email_unverified": "{provider} has not verified your email address.",
    "not_provisioned": "There is no Cognis account for you here. Ask an administrator.",
    "password_account": "Your Cognis account has a password. Sign in with it, then link "
    "{provider} in Settings, Account.",
    "account_disabled": "This Cognis account is disabled. Ask an administrator.",
    "identity_conflict": "Your Cognis account is linked to another {provider} account. Ask an "
    "administrator to remove that link.",
    "identity_taken": "This {provider} account is linked to another Cognis account.",
    "already_linked": "Your account is already linked to {provider}. Unlink it first.",
    "last_sign_in_method": "This is the only way you can sign in. Ask an administrator to set a "
    "password first.",
    "rate_limited": "Too many sign-in attempts. Wait a minute and try again.",
}
_STATUS: Final[dict[SsoErrorCode, int]] = {
    "not_found": 404,
    "unavailable": 502,
    "provider_denied": 403,
    "cancelled": 403,
    "expired": 409,
    "email_missing": 403,
    "email_unverified": 403,
    "not_provisioned": 403,
    "password_account": 403,
    "account_disabled": 403,
    "identity_conflict": 409,
    "identity_taken": 409,
    "already_linked": 409,
    "last_sign_in_method": 409,
    "rate_limited": 429,
}


class SsoLoginError(Exception):
    """A sign-in or link cannot go on. ``reason`` is a content-free label for logs."""

    def __init__(self, code: SsoErrorCode, reason: str, *, provider: str = "The provider") -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.status = _STATUS[code]
        self.message = _MESSAGES[code].format(provider=provider)


class SsoAttempt(SealedStep):
    """A sign-in or link this browser or native app started."""

    provider: str
    state: str
    nonce: str
    verifier: str
    return_to: str
    # Native sign-in: the S256 challenge of the secret the app keeps.
    handoff: str | None = None
    # Linking: the account, as it was when its owner confirmed the password.
    account: str | None = None
    auth_version: int | None = None


class SsoReturn(SealedStep):
    """An attempt that came back with an authorization code."""

    attempt: SsoAttempt
    code: str


@dataclass(frozen=True, slots=True)
class Landing:
    """Where the browser goes after the provider sent it back, and what it keeps."""

    location: str
    # Sealed :class:`SsoReturn` for the cookie; None ends the attempt.
    sealed: str | None = None


@dataclass(frozen=True, slots=True)
class SsoAccount:
    """The account an identity signs in to, and how it was found."""

    user: User
    outcome: SsoOutcome


@dataclass(frozen=True, slots=True)
class LinkedIdentity:
    """One identity linked to an account, for the person and administrators."""

    provider: str
    provider_name: str
    available: bool
    provider_email: str | None
    linked_at: datetime
    last_login_at: datetime | None


@dataclass(frozen=True, slots=True)
class SsoLogins:
    """Signs people in through the configured identity providers."""

    providers: Mapping[str, SsoProvider]
    sealer: Sealer
    finishes: RequestRateLimiter = field(
        default_factory=lambda: RequestRateLimiter(write_requests_per_minute=FINISHES_PER_MINUTE)
    )

    def provider(self, provider_id: str) -> SsoProvider:
        """Return a configured provider, or raise ``not_found``."""
        provider = self.providers.get(provider_id)
        if provider is None:
            raise SsoLoginError("not_found", "provider_not_configured")
        return provider

    def name(self, provider_id: str) -> str:
        """The name people know a provider by, also after it was removed."""
        provider = self.providers.get(provider_id)
        return provider.config.name if provider is not None else provider_id

    # --- The way there ---

    async def start(
        self, provider_id: str, *, return_to: str | None, handoff: str | None
    ) -> tuple[str, str]:
        """Return the provider's sign-in address and the sealed attempt for the cookie."""
        if handoff is not None and not _valid_challenge(handoff):
            raise SsoLoginError("expired", "handoff_invalid")
        return await self._begin(
            provider_id, return_to=safe_return_path(return_to), handoff=handoff
        )

    async def start_linking(self, provider_id: str, account: User) -> tuple[str, str]:
        """Start to link an identity to an account whose owner just confirmed the password."""
        return await self._begin(provider_id, return_to="/", account=account)

    async def _begin(
        self,
        provider_id: str,
        *,
        return_to: str,
        handoff: str | None = None,
        account: User | None = None,
    ) -> tuple[str, str]:
        provider = self.provider(provider_id)
        attempt = SsoAttempt(
            expires_at=self.sealer.expiry(ATTEMPT_SECONDS),
            provider=provider_id,
            state=new_secret(),
            nonce=new_secret(),
            verifier=new_secret(),
            return_to=return_to,
            handoff=handoff,
            account=account.email if account else None,
            auth_version=account.auth_version if account else None,
        )
        try:
            url = await provider.authorization_url(
                state=attempt.state,
                nonce=attempt.nonce,
                code_challenge=code_challenge(attempt.verifier),
            )
        except SsoProviderError as exc:
            raise SsoLoginError(exc.code, exc.reason, provider=provider.config.name) from exc
        return url, self.sealer.seal(attempt)

    # --- The way back ---

    def receive(self, provider_id: str, query: Mapping[str, str], sealed: str | None) -> Landing:
        """Take what the provider sent with the browser out of the address at once.

        A browser continues in the web app, which posts to finish the sign-in. A native app's
        session ends at ``NATIVE_CALLBACK`` with the sealed result.
        """
        attempt = self.sealer.open(SsoAttempt, sealed)
        provider = self.providers.get(provider_id)
        if (
            attempt is None
            or provider is None
            or attempt.provider != provider_id
            # Another browser or another attempt started this one.
            or not _same(attempt.state, query.get("state"))
        ):
            return Landing(_login_page("failed", reason="expired"))
        if not provider.accepts_response_issuer(query.get("iss")):
            # Somebody else answers than who was asked (RFC 9207).
            return self._landing(attempt, "failed", reason="unavailable")
        error = query.get("error")
        if error == "access_denied":
            return self._landing(attempt, "cancelled")
        if error is not None:
            return self._landing(attempt, "failed", reason="unavailable")
        code = query.get("code")
        if not code or len(code) > _MAX_CODE_LENGTH:
            return self._landing(attempt, "failed", reason="unavailable")
        # The page to return to is in the address already; the cookie needs the room.
        returned = SsoReturn(
            expires_at=self.sealer.expiry(RETURN_SECONDS),
            attempt=attempt.model_copy(update={"return_to": "/"}),
            code=code,
        )
        sealed_return = self.sealer.seal(returned)
        if attempt.handoff is not None:
            return Landing(f"{NATIVE_CALLBACK}?{urlencode({'result': sealed_return})}")
        if len(sealed_return) > _MAX_COOKIE_VALUE:
            # A browser would drop the cookie, and the sign-in would end as expired.
            logger.warning(
                "sso: authorization code too long for the browser cookie",
                extra={"extra_data": {"provider": provider_id, "code_length": len(code)}},
            )
            return self._landing(attempt, "failed", reason="unavailable")
        return Landing(self._location(attempt, "return"), sealed=sealed_return)

    def _landing(self, attempt: SsoAttempt, outcome: str, *, reason: str | None = None) -> Landing:
        if attempt.handoff is not None:
            return Landing(f"{NATIVE_CALLBACK}?{urlencode({'error': outcome})}")
        return Landing(self._location(attempt, outcome, reason=reason))

    def _location(self, attempt: SsoAttempt, outcome: str, *, reason: str | None = None) -> str:
        if attempt.account is not None:
            query = {"tab": "account", "sso": outcome, "provider": attempt.provider}
            if reason is not None:
                query["reason"] = reason
            return f"/settings?{urlencode(query)}"
        return _login_page(
            outcome, provider=attempt.provider, reason=reason, return_to=attempt.return_to
        )

    def returned(
        self,
        *,
        cookie: str | None,
        result: str | None = None,
        handoff_secret: str | None = None,
        linking: bool,
    ) -> SsoReturn:
        """Open what :meth:`receive` sealed: from the cookie, or a native app's result.

        A native result opens only with the secret whose challenge started the attempt.
        """
        if result is not None:
            returned = self.sealer.open(SsoReturn, result)
            valid = (
                returned is not None
                and returned.attempt.handoff is not None
                and handoff_secret is not None
                and len(handoff_secret) in _HANDOFF_SECRET_LENGTHS
                and handoff_secret.isascii()
                and _same(returned.attempt.handoff, code_challenge(handoff_secret))
            )
        else:
            returned = self.sealer.open(SsoReturn, cookie)
            valid = returned is not None and returned.attempt.handoff is None
        if not valid or returned is None or (returned.attempt.account is not None) != linking:
            raise SsoLoginError("expired", "return_missing_or_mismatched")
        return returned

    async def prove(self, returned: SsoReturn, *, client_ip: str) -> SsoIdentity:
        """Exchange the code at the provider. Hold no database session."""
        if not await self.finishes.allow(user_key=f"sso:{client_ip}", path="", method="POST"):
            raise SsoLoginError("rate_limited", "finish_rate_limited")
        attempt = returned.attempt
        provider = self.provider(attempt.provider)
        try:
            return await provider.authenticate(
                code=returned.code, code_verifier=attempt.verifier, nonce=attempt.nonce
            )
        except SsoProviderError as exc:
            raise SsoLoginError(exc.code, exc.reason, provider=provider.config.name) from exc

    # --- The account ---

    async def account(
        self, session: AsyncSession, provider_id: str, identity: SsoIdentity
    ) -> SsoAccount:
        """Return the account the identity signs in to, locked until the commit.

        Links or creates it at a first sign-in. Raises ``IntegrityError`` when a concurrent
        first sign-in of the same identity links it first; the caller tries once more.
        """
        name = self.name(provider_id)
        known = await identity_for(session, issuer=identity.issuer, subject=identity.subject)
        if known is not None:
            return await self._known(session, known.user_email, identity, name)

        if identity.email is None:
            raise SsoLoginError("email_missing", "email_claim_missing", provider=name)
        if not identity.email_verified:
            raise SsoLoginError("email_unverified", "email_not_verified", provider=name)
        found = await _user_with_email(session, identity.email, name)
        if found is not None:
            user = await lock_user(session, found.email, no_key=True)
            if user is None:
                raise SsoLoginError("not_provisioned", "account_deleted", provider=name)
            # A concurrent first sign-in of this identity held the lock and linked it.
            linked = await identity_for(session, issuer=identity.issuer, subject=identity.subject)
            if linked is not None:
                return await self._known(session, linked.user_email, identity, name)
            _require_usable(user, name)
            if user.password_hash is not None:
                raise SsoLoginError("password_account", "account_has_password", provider=name)
            if await user_identity(session, user_email=user.email, provider_id=provider_id):
                # The provider recreated the person, or another person has the address now.
                raise SsoLoginError("identity_conflict", "linked_to_other_subject", provider=name)
            await self._link(session, provider_id, identity, user, signed_in=True)
            return SsoAccount(user=user, outcome="linked")

        email = _new_account_email(identity.email)
        domains = await get_setting_value(session, SSO_AUTO_PROVISION_DOMAINS_KEY, [])
        if email is None or not _domain_allowed(email, domains):
            raise SsoLoginError("not_provisioned", "auto_provision_not_allowed", provider=name)
        user = await create_user(
            session, email=email, name=identity.name, password_hash=None, role="user"
        )
        await self._link(session, provider_id, identity, user, signed_in=True)
        return SsoAccount(user=user, outcome="created")

    async def _known(
        self, session: AsyncSession, email: str, identity: SsoIdentity, name: str
    ) -> SsoAccount:
        user = await lock_user(session, email, no_key=True)
        # Unlinking holds the same lock; what it removed is gone now.
        known = await identity_for(session, issuer=identity.issuer, subject=identity.subject)
        if user is None or known is None or known.user_email != user.email:
            raise SsoLoginError("expired", "link_removed", provider=name)
        _require_usable(user, name)
        known.last_login_at = datetime.now(UTC)
        known.provider_email = identity.email
        return SsoAccount(user=user, outcome="known")

    async def link(
        self, session: AsyncSession, returned: SsoReturn, identity: SsoIdentity, *, current: str
    ) -> None:
        """Link the identity to the account that started the attempt. The caller commits."""
        attempt = returned.attempt
        name = self.name(attempt.provider)
        if attempt.account != current:
            raise SsoLoginError("expired", "link_started_by_another_account", provider=name)
        user = await lock_user(session, current, no_key=True)
        # A new password, signing out everywhere or unlinking end what began before.
        if user is None or not user.is_active or user.auth_version != attempt.auth_version:
            raise SsoLoginError("expired", "account_changed", provider=name)
        known = await identity_for(session, issuer=identity.issuer, subject=identity.subject)
        if known is not None:
            if known.user_email == user.email and known.provider_id == attempt.provider:
                return
            raise SsoLoginError("identity_taken", "identity_linked_elsewhere", provider=name)
        if await user_identity(session, user_email=user.email, provider_id=attempt.provider):
            raise SsoLoginError("already_linked", "account_linked_at_provider", provider=name)
        await self._link(session, attempt.provider, identity, user, signed_in=False)

    async def _link(
        self,
        session: AsyncSession,
        provider_id: str,
        identity: SsoIdentity,
        user: User,
        *,
        signed_in: bool,
    ) -> None:
        await create_identity(
            session,
            provider_id=provider_id,
            issuer=identity.issuer,
            subject=identity.subject,
            user_email=user.email,
            provider_email=identity.email,
            signed_in=signed_in,
        )
        logger.info(
            "sso: identity linked",
            extra={"extra_data": {"provider": provider_id, "signed_in": signed_in}},
        )

    async def unlink(
        self, session: AsyncSession, email: str, provider_id: str, *, by_owner: bool
    ) -> bool:
        """Remove an account's identity at a provider and sign the account out everywhere.

        False when there was none. The owner cannot remove the only way to sign in to an
        account without a password; an administrator can, and the next sign-in by verified
        email links it again. The caller commits.
        """
        user = await lock_user(session, email, no_key=True)
        if user is None:
            return False
        # A link of a provider that is no longer configured opens nothing; it may always go.
        if by_owner and user.password_hash is None and provider_id in self.providers:
            others = [
                row
                for row in (await user_identities(session, [email])).get(email, [])
                if row.provider_id != provider_id and row.provider_id in self.providers
            ]
            if not others:
                raise SsoLoginError(
                    "last_sign_in_method", "only_sign_in_method", provider=self.name(provider_id)
                )
        if not await delete_identity(session, user_email=email, provider_id=provider_id):
            return False
        # Whoever came in through this identity has to leave too, as after a new password.
        await revoke_user_auth_sessions(session, user_email=email)
        return True

    async def identities(
        self, session: AsyncSession, emails: list[str]
    ) -> dict[str, list[LinkedIdentity]]:
        """The linked identities of each account."""
        rows = await user_identities(session, emails)
        return {email: [self._linked(row) for row in linked] for email, linked in rows.items()}

    def _linked(self, row: UserSsoIdentity) -> LinkedIdentity:
        return LinkedIdentity(
            provider=row.provider_id,
            provider_name=self.name(row.provider_id),
            available=row.provider_id in self.providers,
            provider_email=row.provider_email,
            linked_at=row.created_at,
            last_login_at=row.last_login_at,
        )


def safe_return_path(raw: str | None) -> str:
    """Return ``raw`` when it is a path on this site, otherwise ``/``.

    Nothing a browser could read as another host passes (``//host``, ``/\\host``).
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


def _login_page(
    outcome: str,
    *,
    provider: str | None = None,
    reason: str | None = None,
    return_to: str | None = None,
) -> str:
    query = {"sso": outcome}
    if provider is not None:
        query["provider"] = provider
    if reason is not None:
        query["reason"] = reason
    if return_to and return_to != "/":
        query["returnTo"] = return_to
    return f"/login?{urlencode(query)}"


def _same(expected: str, presented: str | None) -> bool:
    return presented is not None and hmac.compare_digest(expected.encode(), presented.encode())


def _valid_challenge(value: str) -> bool:
    return len(value) == 43 and all(
        character.isascii() and (character.isalnum() or character in "-_") for character in value
    )


def _require_usable(user: User, provider: str) -> None:
    if user.role == "system":
        raise SsoLoginError("not_provisioned", "system_account", provider=provider)
    if not user.is_active:
        raise SsoLoginError("account_disabled", "account_disabled", provider=provider)


async def _user_with_email(session: AsyncSession, email: str, provider: str) -> User | None:
    """The account an email names. Letter case is ignored unless that is ambiguous."""
    candidates = await users_with_email(session, email)
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    exact = [user for user in candidates if user.email == email]
    if len(exact) == 1:
        return exact[0]
    raise SsoLoginError("identity_conflict", "email_matches_several_accounts", provider=provider)


def _new_account_email(email: str) -> str | None:
    """The email of a new account: valid for every API that takes one, in lower case."""
    try:
        return str(_EMAIL.validate_python(email)).lower()
    except ValidationError:
        return None


def _domain_allowed(email: str, allowed: object) -> bool:
    """Only listed domains; an empty or broken list allows none."""
    if not isinstance(allowed, list):
        return False
    domains = {item.strip().casefold() for item in allowed if isinstance(item, str)}
    return email.rsplit("@", 1)[-1].casefold() in domains
